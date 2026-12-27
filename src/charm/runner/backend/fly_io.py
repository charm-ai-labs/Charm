import asyncio
import base64
import gzip
import logging
import os
import textwrap
from typing import AsyncGenerator, Optional, Tuple

import aiohttp

from ...contracts import openclaw_model
from ...runner.protocol import sse_pack
from .base import ExecutionBackend, RunConfig
from .fly_api_client import FlyApiClient, machine_env

logger = logging.getLogger("charm.runner.fly_io")


MACHINE_POLL_INTERVAL = 3
MACHINE_POLL_MAX_ATTEMPTS = 40  # 40 × 3s = 120s — image pull can take ~45-60s on first boot
MACHINE_HEALTH_POLL_INTERVAL = 3
MACHINE_HEALTH_MAX_ATTEMPTS = 40  # 40 × 3s = 120s — bootstrap + image pull can exceed 60s on first boot
MACHINE_TRANSITIONAL_STATES = ("stopping", "restarting", "replacing")
DAEMON_AGENT_PORT = 8000


def _matches_workspace(machine: Optional[dict], machine_id: str, volume_id: Optional[str], agent_id: str, user_id: str) -> bool:
    """Never act on a stale database mapping after a machine or volume replacement."""
    if not machine or not machine_id or machine.get("id") != machine_id or not volume_id or not user_id or not agent_id:
        return False
    config = machine.get("config")
    if not isinstance(config, dict):
        return False
    owner = config.get("env")
    mounts = config.get("mounts")
    return (
        isinstance(owner, dict)
        and owner.get("CHARM_USER_ID") == user_id and owner.get("CHARM_AGENT_ID") == agent_id
        and isinstance(mounts, list) and len(mounts) == 1 and isinstance(mounts[0], dict)
        and mounts[0].get("path") == "/workspace" and mounts[0].get("volume") == volume_id
    )


def _matches_image(machine: dict, image: str) -> bool:
    """Fly may normalize a reference. Prefer the reported digest when available."""
    digest = (machine.get("image_ref") or {}).get("digest")
    if digest and "@sha256:" in image:
        return digest == image.rsplit("@", 1)[1]
    return machine.get("config", {}).get("image") == image


class FlyIoBackend(ExecutionBackend):

    def __init__(self):
        self._running_jobs: dict[str, tuple[str, str]] = {}
        self.api_token = os.getenv("FLY_API_TOKEN")
        self.app_name = os.getenv("FLY_APP_NAME")
        self.region = os.getenv("FLY_REGION", "sjc")

        self.api: Optional[FlyApiClient]
        if self.api_token and self.app_name:
            self.api = FlyApiClient(self.api_token, self.app_name, self.region)
        else:
            self.api = None

        if not self.app_name:
            logger.warning("FLY_APP_NAME is not set. Daemon mode will fail.")



    def _load_daemon_record(self, supabase_client, agent_id: str, user_id: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """Returns (machine_id, volume_id, status)."""
        try:
            result = (
                supabase_client.table("daemon_machines")
                .select("fly_machine_id,fly_volume_id,status")
                .eq("agent_id", agent_id)
                .eq("user_id", user_id)
                .maybe_single()
                .execute()
            )
            if result and result.data:
                if not result.data.get("fly_machine_id") or not result.data.get("fly_volume_id"):
                    raise ValueError("Incomplete daemon record")
                return (
                    result.data.get("fly_machine_id"),
                    result.data.get("fly_volume_id"),
                    result.data.get("status"),
                )
        except Exception as e:
            raise RuntimeError("Cannot verify daemon record") from e
        return None, None, None

    def _save_daemon_record(self, supabase_client, agent_id: str, user_id: str, machine_id: str, volume_id: Optional[str]):
        try:
            supabase_client.table("daemon_machines").insert(
                {
                    "agent_id": agent_id,
                    "user_id": user_id,
                    "fly_machine_id": machine_id,
                    "fly_volume_id": volume_id,
                    "status": "running",
                }
            ).execute()
        except Exception as e:
            raise RuntimeError("Cannot confirm new daemon record") from e

    def _generate_bootstrap_script(self) -> str:
        """Return a base64-encoded bootstrap bash script.

        The script writes a minimal Python HTTP server to /tmp/cd.py then
        exec-replaces itself with it.  The server exposes:
          GET  /health  → {"status":"ok"}
          POST /job     → run openclaw agent, stream SSE back
          POST /cancel  → stop one authenticated job without stopping the daemon
        """
        daemon_server_py = textwrap.dedent(r"""
            import json,subprocess,os,threading,signal
            from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
            SECRET=os.environ.get("RUNNER_DAEMON_SECRET","") or os.environ.get("CHARM_INTERNAL_SECRET","")
            JOB_LOCK=threading.Lock()
            STATE_LOCK=threading.Lock()
            ACTIVE={}
            REGISTERED=set()
            CANCELLED=set()
            def _resolve_snapshot_archive(snap_path,snap_url,snap_paths_json):
                import json as _json,os as _os,urllib.request as _urlreq
                paths=[]
                if snap_path:
                    paths.append(snap_path)
                if snap_paths_json:
                    try:
                        extra=_json.loads(snap_paths_json)
                        if isinstance(extra,list):
                            for p in extra:
                                if isinstance(p,str) and p and p not in paths:
                                    paths.append(p)
                    except Exception:
                        pass
                for p in paths:
                    if p and _os.path.isfile(p):
                        return p
                if snap_url and paths:
                    target=paths[0]
                    try:
                        _os.makedirs(_os.path.dirname(target),exist_ok=True)
                        with _urlreq.urlopen(snap_url,timeout=180) as resp:
                            data=resp.read()
                        with open(target,"wb") as out:
                            out.write(data)
                        if _os.path.isfile(target):
                            return target
                    except Exception:
                        pass
                return None
            def _openclaw_home():
                return os.path.join(os.path.expanduser("~"),".openclaw")
            def _snapshot_has_state(ws):
                try:
                    for name in os.listdir(ws):
                        if name!=".snapshots":
                            return True
                except Exception:
                    pass
                oc=_openclaw_home()
                try:
                    return os.path.isdir(oc) and bool(os.listdir(oc))
                except Exception:
                    return False
            class H(BaseHTTPRequestHandler):
                def log_message(self,*a):pass
                def do_GET(self):
                    if self.path=="/health":
                        b=b'{"status":"ok"}'
                        self.send_response(200)
                        self.send_header("Content-Type","application/json")
                        self.send_header("Content-Length",str(len(b)))
                        self.end_headers()
                        self.wfile.write(b)
                    else:
                        self.send_response(404)
                        self.end_headers()
                def do_POST(self):
                    if self.path=="/cancel":
                        if not SECRET or self.headers.get("X-Daemon-Secret")!=SECRET:
                            self.send_response(401)
                            self.end_headers()
                            return
                        try:
                            p=json.loads(self.rfile.read(int(self.headers.get("Content-Length",0))))
                            rid=p["run_id"]
                        except Exception:
                            self.send_response(400)
                            self.end_headers()
                            return
                        with STATE_LOCK:
                            known=rid in REGISTERED
                            proc=ACTIVE.get(rid)
                            if known:CANCELLED.add(rid)
                        if not known:
                            self.send_response(404)
                            self.end_headers()
                            return
                        if proc:
                            try:
                                os.killpg(proc.pid,signal.SIGTERM)
                                try:proc.wait(timeout=2)
                                except subprocess.TimeoutExpired:
                                    os.killpg(proc.pid,signal.SIGKILL)
                                    proc.wait(timeout=5)
                            except ProcessLookupError:pass
                            try:os.killpg(proc.pid,signal.SIGKILL)
                            except ProcessLookupError:pass
                        stopped=proc is not None and proc.poll() is not None
                        body=json.dumps({"status":"cancelled" if stopped else "cancelling"}).encode()
                        self.send_response(200 if stopped else 202)
                        self.send_header("Content-Type","application/json")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    # Only control requests are concurrent; workspace jobs stay serialized.
                    with JOB_LOCK:
                        try:self._handle_post()
                        finally:
                            rid=getattr(self,"run_id",None)
                            with STATE_LOCK:
                                ACTIVE.pop(rid,None)
                                REGISTERED.discard(rid)
                                CANCELLED.discard(rid)
                def _handle_post(self):
                    if self.path=="/release":
                        if not SECRET or self.headers.get("X-Daemon-Secret")!=SECRET:
                            self.send_error(401)
                            return
                        try:
                            import io,tarfile,urllib.request,yaml
                            n=int(self.headers.get("Content-Length",0))
                            if n<=0 or n>16384:raise ValueError()
                            probe=json.loads(self.rfile.read(n))
                            ws=Path(probe["workspace"])
                            if not ws.is_dir() or ws.is_symlink():raise ValueError()
                            result={"boot":os.getenv("CHARM_RELEASE_BOOT"),"state":persistent_state(ws,probe["adapter"])}
                            if probe.get("bundle_url"):
                                with urllib.request.urlopen(probe["bundle_url"],timeout=60) as response:
                                    payload=response.read(100*1024*1024+1)
                                result.update(verify_loaded_bundle(ws,payload,probe["adapter"],yaml.safe_load))
                            data=json.dumps(result).encode()
                        except Exception:
                            self.send_error(409)
                            return
                        self.send_response(200)
                        self.send_header("Content-Type","application/json")
                        self.send_header("Content-Length",str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    if self.path=="/restore":
                        if not SECRET or self.headers.get("X-Daemon-Secret")!=SECRET:
                            self.send_response(401)
                            self.end_headers()
                            return
                        try:
                            n=int(self.headers.get("Content-Length",0))
                            p=json.loads(self.rfile.read(n))
                        except Exception:
                            self.send_response(400)
                            self.end_headers()
                            return
                        ws=p.get("workspace","/workspace/agent_code")
                        snap_path=p.get("snapshot_path","")
                        snap_url=p.get("snapshot_url","")
                        snap_paths_json=p.get("snapshot_paths_json","")
                        self.send_response(200)
                        self.send_header("Content-Type","text/event-stream")
                        self.send_header("Cache-Control","no-cache")
                        self.send_header("X-Accel-Buffering","no")
                        self.end_headers()
                        def emit(d):
                            try:
                                self.wfile.write(("data: "+d+"\n\n").encode())
                                self.wfile.flush()
                            except Exception:pass
                        import shutil,tarfile
                        emit(json.dumps({"type":"status","content":"Restoring workspace from snapshot..."}))
                        resolved=_resolve_snapshot_archive(snap_path,snap_url,snap_paths_json)
                        if resolved:
                            expected=p.get("digest") or p.get("env",{}).get("CHARM_BACKUP_DIGEST")
                            try:
                                restore_backup(ws,resolved,expected)
                            except Exception:
                                emit(json.dumps({"type":"error","content":"Backup verification or restore failed"}))
                                return
                            emit(json.dumps({"type":"status","content":"Workspace restored successfully."}))
                            emit(json.dumps({"type":"final","content":"ROLLBACK_RESTORE_COMPLETE"}))
                            emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":0}}))
                        else:
                            emit(json.dumps({"type":"status","content":"Workspace unchanged"}))
                            emit(json.dumps({"type":"error","content":"Snapshot not found"}))
                            emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":1}}))
                        return
                    if self.path!="/job":
                        self.send_response(404)
                        self.end_headers()
                        return
                    if not SECRET or self.headers.get("X-Daemon-Secret")!=SECRET:
                        self.send_response(401)
                        self.end_headers()
                        return
                    try:
                        n=int(self.headers.get("Content-Length",0))
                        p=json.loads(self.rfile.read(n))
                    except Exception:
                        self.send_response(400)
                        self.end_headers()
                        return
                    msg=p.get("message","")
                    self.run_id=p.get("run_id","")
                    with STATE_LOCK:REGISTERED.add(self.run_id)
                    ws=p.get("workspace","/workspace/agent_code")
                    agent=p.get("agent","main")
                    burl=p.get("bundle_url","")
                    xenv=p.get("env",{})
                    snap_path=xenv.get("CHARM_ROLLBACK_SNAPSHOT_PATH","")
                    snap_url=xenv.get("CHARM_ROLLBACK_SNAPSHOT_URL","")
                    snap_paths_json=xenv.get("CHARM_ROLLBACK_SNAPSHOT_PATHS","")
                    if snap_path or snap_url or snap_paths_json:
                        self.send_response(200)
                        self.send_header("Content-Type","text/event-stream")
                        self.send_header("Cache-Control","no-cache")
                        self.send_header("X-Accel-Buffering","no")
                        self.end_headers()
                        def emit(d):
                            try:
                                self.wfile.write(("data: "+d+"\n\n").encode())
                                self.wfile.flush()
                            except Exception:pass
                        import shutil,tarfile
                        emit(json.dumps({"type":"status","content":"Restoring workspace from snapshot..."}))
                        resolved=_resolve_snapshot_archive(snap_path,snap_url,snap_paths_json)
                        if resolved:
                            expected=p.get("digest") or p.get("env",{}).get("CHARM_BACKUP_DIGEST")
                            try:
                                restore_backup(ws,resolved,expected)
                            except Exception:
                                emit(json.dumps({"type":"error","content":"Backup verification or restore failed"}))
                                return
                            emit(json.dumps({"type":"status","content":"Workspace restored successfully."}))
                            emit(json.dumps({"type":"final","content":"ROLLBACK_RESTORE_COMPLETE"}))
                            emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":0}}))
                        else:
                            emit(json.dumps({"type":"status","content":"Workspace unchanged"}))
                            emit(json.dumps({"type":"error","content":"Snapshot not found"}))
                            emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":1}}))
                        return
                    self.send_response(200)
                    self.send_header("Content-Type","text/event-stream")
                    self.send_header("Cache-Control","no-cache")
                    self.send_header("X-Accel-Buffering","no")
                    self.end_headers()
                    def emit(d):
                        try:
                            self.wfile.write(("data: "+d+"\n\n").encode())
                            self.wfile.flush()
                        except Exception:pass
                    adapter=xenv.get("CHARM_RUNTIME_ADAPTER","openclaw")
                    # Only the OpenClaw assets live in the persistent workspace.
                    # Other runtimes load the exact registered bundle on each job.
                    marker=os.path.join(ws,".charm_installed")
                    if adapter=='openclaw' and burl and not os.path.isfile(marker) and not xenv.get("CHARM_UPGRADE_SNAPSHOT_VERSION"):
                        emit(json.dumps({"type":"status","content":"Installing agent bundle..."}))
                        try:
                            import urllib.request,tarfile,io
                            os.makedirs(ws,exist_ok=True)
                            with urllib.request.urlopen(burl,timeout=60) as r:
                                data=r.read()
                            if hashlib.sha256(data).hexdigest()!=xenv.get("CHARM_BUNDLE_SHA256"):
                                raise ValueError("Bundle digest mismatch")
                            with tarfile.open(fileobj=io.BytesIO(data),mode="r:gz") as t:
                                if any(not (entry.isfile() or entry.isdir()) or ".snapshots" in Path(entry.name).parts for entry in t.getmembers()):
                                    raise ValueError("Invalid archive")
                                t.extractall(ws,filter="data")
                            open(marker,"w").close()
                            emit(json.dumps({"type":"status","content":"Agent bundle ready."}))
                        except Exception as e:
                            emit(json.dumps({"type":"error","content":"Bundle setup failed"}))
                            return
                    base_env={k:v for k,v in os.environ.items() if not k.endswith("_ACCESS_TOKEN") and not k.startswith("NANGO_") and k not in {"CHARM_NANGO_MCP_URL","CHARM_NANGO_SESSION_TOKEN"}}
                    env={**base_env,**xenv,"CHARM_WORKSPACE_DIR":ws}
                    for key in list(env):
                        if key.startswith("NANGO_") or key in {"CHARM_INTERNAL_SECRET","RUNNER_DAEMON_SECRET","CHARM_BOOTSTRAP_SCRIPT","CHARM_BUNDLE_SUPABASE_URL"}:env.pop(key,None)
                    if adapter!="openclaw":
                        try:
                            import urllib.request,tarfile,io,sys
                            with urllib.request.urlopen(burl,timeout=60) as r:
                                data=r.read()
                            if hashlib.sha256(data).hexdigest()!=xenv.get("CHARM_BUNDLE_SHA256"):
                                raise ValueError("Bundle digest mismatch")
                            os.makedirs(ws,exist_ok=True)
                            with tempfile.TemporaryDirectory() as project:
                                with tarfile.open(fileobj=io.BytesIO(data),mode="r:gz") as t:
                                    if any(not (e.isfile() or e.isdir()) for e in t):
                                        raise ValueError("Invalid bundle")
                                    t.extractall(project,filter="data")
                                code="from charm.core.loader import CharmLoader;import sys,json;obj=CharmLoader.load('.');res=obj.invoke(json.load(sys.stdin));print('RESULT '+json.dumps(res))"
                                with STATE_LOCK:
                                    if self.run_id in CANCELLED:
                                        emit(json.dumps({"type":"cancelled","content":{"run_id":self.run_id}}))
                                        return
                                    proc=subprocess.Popen([sys.executable,"-c",code],cwd=project,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
                                    ACTIVE[self.run_id]=proc
                                stdout,_=proc.communicate(json.dumps(p["input"]).encode())
                                with STATE_LOCK:cancelled=self.run_id in CANCELLED
                                if cancelled:
                                    emit(json.dumps({"type":"cancelled","content":{"run_id":self.run_id}}))
                                    return
                                result=json.loads(stdout.decode().splitlines()[-1].removeprefix("RESULT "))
                                if proc.returncode or result.get("status")!="success":
                                    raise RuntimeError("Agent execution failed")
                                emit(json.dumps({"type":"final","content":result["output"]}))
                                emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":0}}))
                        except Exception:
                            emit(json.dumps({"type":"error","content":"Daemon bundle or execution failed"}))
                            emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":1}}))
                        return
                    upgrade_snap_ver=xenv.get("CHARM_UPGRADE_SNAPSHOT_VERSION","")
                    if upgrade_snap_ver:
                        try:
                            digest=apply_workspace_update(ws,upgrade_snap_ver,xenv["CHARM_UPGRADE_PLAN"])
                            emit(json.dumps({"type":"status","content":"Snapshot verified: "+digest}))
                            emit(json.dumps({"type":"final","content":"UPGRADE_COMPLETE: verified"}))
                            emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":0}}))
                            return
                        except ValueError:
                            emit(json.dumps({"type":"status","content":"Workspace unchanged"}))
                            emit(json.dumps({"type":"error","content":"Conflicting or unverifiable workspace"}))
                            return
                        except Exception:
                            emit(json.dumps({"type":"error","content":"Backup failed"}))
                            return
                    # Write openclaw.json so openclaw routes LLM calls through the Charm proxy.
                    # CHARM_LLM_PROXY_BASE and CHARM_LLM_PROXY_KEY are forwarded in xenv.
                    proxy_base=xenv.get("CHARM_LLM_PROXY_BASE","").strip()
                    proxy_key=xenv.get("CHARM_LLM_PROXY_KEY","").strip()
                    oc_cfg={}
                    configure_openclaw_model(oc_cfg,xenv.get("CHARM_LLM_MODEL",""),proxy_base,proxy_key,"litellm")
                    # An isolated config prevents this run from reusing an older job's model or key.
                    if not proxy_base or not proxy_key:
                        emit(json.dumps({"type":"status","content":"No model proxy configured"}))
                    cmd=["openclaw","agent","--local","--agent",agent,"--message",msg,"--json"]
                    try:
                        import re as _re
                        # Capture both stdout and stderr: openclaw --json writes output to stderr
                        with tempfile.NamedTemporaryFile(mode="w",suffix=".json") as model_file:
                            json.dump(oc_cfg,model_file)
                            model_file.flush()
                            env["OPENCLAW_CONFIG_PATH"]=model_file.name
                            with STATE_LOCK:
                                if self.run_id in CANCELLED:
                                    emit(json.dumps({"type":"cancelled","content":{"run_id":self.run_id}}))
                                    return
                                proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,start_new_session=True)
                                ACTIVE[self.run_id]=proc
                            stdout_data,stderr_data=proc.communicate()
                        with STATE_LOCK:cancelled=self.run_id in CANCELLED
                        if cancelled:
                            emit(json.dumps({"type":"cancelled","content":{"run_id":self.run_id}}))
                            return
                        # Parse the complete --json output and emit a final event
                        if proc.returncode==0:
                            parsed=False
                            # Try stderr first (openclaw --json output), then stdout as fallback
                            for raw in [stderr_data,stdout_data]:
                                clean=_re.sub(r"\x1b\[[0-9;]*[mA-Za-z]","",raw.decode("utf-8","replace"))
                                # Find the start of the JSON object, skipping any log lines before it
                                json_start=clean.find("{")
                                if json_start<0:continue
                                try:
                                    result_json=json.loads(clean[json_start:])
                                    texts=[p.get("text","") for p in result_json.get("payloads",[]) if p.get("text")]
                                    final_text="\n".join(texts).strip()
                                    if final_text:
                                        emit(json.dumps({"type":"final","content":final_text}))
                                    parsed=True
                                    break
                                except Exception:pass
                            if not parsed:
                                emit(json.dumps({"type":"error","content":"Could not parse agent JSON output"}))
                        emit(json.dumps({"type":"internal_run_finished","content":{"exit_code":proc.returncode}}))
                    except BrokenPipeError:pass
                    except Exception as e:
                        emit(json.dumps({"type":"error","content":"Daemon execution failed"}))
            print("[Charm Daemon] Listening on :8000",flush=True)
            ThreadingHTTPServer(("0.0.0.0",8000),H).serve_forever()
        """).strip()

        from pathlib import Path
        helper = Path(__file__).parent.parent / "workspace_backup.py"
        daemon_server_py = helper.read_text() + "\n" + Path(openclaw_model.__file__).read_text() + "\n" + daemon_server_py
        library, startup = daemon_server_py.split('print("[Charm Daemon] Listening', 1)
        packed = base64.b64encode(gzip.compress(library.encode(), mtime=0)).decode()
        daemon_server_py = f'import base64,gzip;exec(gzip.decompress(base64.b64decode("{packed}")))'
        daemon_server_py += '\nprint("[Charm Daemon] Listening' + startup
        bash_script = (
            "#!/bin/bash\nset -e\nmkdir -p /workspace\n"
            "cat > /tmp/cd.py << 'PYEOF'\n"
            + daemon_server_py
            + "\nPYEOF\nexec python3 /tmp/cd.py\n"
        )
        return base64.b64encode(bash_script.encode()).decode()

    async def get_machine_status(self, supabase_client, agent_id: str, user_id: str) -> dict:
        """Get current daemon machine status. Returns machine_id, state, and status."""
        if not self.api_token or not self.app_name or not self.api:
            return {"available": False, "error": "Fly.io not configured"}
        api = self.api

        try:
            machine_id, volume_id, db_status = self._load_daemon_record(supabase_client, agent_id, user_id)
        except RuntimeError:
            return {"available": False, "error": "Cannot verify daemon record"}
        if not machine_id:
            return {"available": True, "exists": False, "status": "not_created"}

        try:
            async with aiohttp.ClientSession() as session:
                machine = await api.get_machine(session, machine_id)
                if not machine or not _matches_workspace(machine, machine_id, volume_id, agent_id, user_id):
                    return {"available": False, "error": "Daemon workspace needs reconciliation"}
                state = machine.get("state")
                return {
                    "available": True,
                    "exists": True,
                    "machine_id": machine_id,
                    "volume_id": volume_id,
                    "state": state,
                    "db_status": db_status,
                }
        except Exception as e:
            logger.error("Error getting machine status: %s", type(e).__name__)
            return {"available": False, "error": "Cannot confirm daemon state"}

    async def control_machine(
        self, supabase_client, agent_id: str, user_id: str, action: str, *, expected_machine_id: Optional[str] = None
    ) -> dict:
        """
        Control daemon machine: pause, restart, terminate.
        Returns result dict with success boolean.
        """
        if not self.api_token or not self.app_name or not self.api:
            return {"success": False, "error": "Fly.io not configured"}
        api = self.api

        try:
            machine_id, volume_id, db_status = self._load_daemon_record(supabase_client, agent_id, user_id)
        except RuntimeError:
            return {"success": False, "error": "Cannot verify daemon record"}
        if expected_machine_id is not None and (machine_id != expected_machine_id or db_status not in ("running", "started")):
            return {"success": False, "error": "Daemon record changed"}
        if not machine_id:
            return {"success": False, "error": "Machine not found, run agent first to create daemon"}

        try:
            async with aiohttp.ClientSession() as session:
                machine = await api.get_machine(session, machine_id)
                if not machine or not _matches_workspace(machine, machine_id, volume_id, agent_id, user_id):
                    return {"success": False, "error": "Daemon workspace needs reconciliation"}

                def tracked(query):
                    if db_status is not None:
                        query = query.eq("status", db_status)
                    return (query.eq("agent_id", agent_id).eq("user_id", user_id)
                            .eq("fly_machine_id", machine_id).eq("fly_volume_id", volume_id).execute())

                if action == "pause":
                    stopped = machine.get("state") in ("stopped", "suspended", "created")
                    if not stopped and await api.stop_machine(session, machine_id):
                        for _ in range(10):
                            await asyncio.sleep(3)
                            state = await api.get_machine_state(session, machine_id)
                            if state == "stopped":
                                stopped = True
                                break
                    if stopped:
                        stopped = bool(tracked(supabase_client.table("daemon_machines").update(
                            {"status": "stopped" if expected_machine_id is not None else "paused", "updated_at": "now()"}
                        )).data)
                    return {"success": stopped, "action": "paused"}

                elif action == "restart":
                    current_state = machine.get("state")
                    if current_state == "started":
                        if expected_machine_id is not None:
                            return {"success": True, "action": "already_started"}
                        restarted = await api.restart_machine(session, machine_id)
                        if restarted:
                            restarted = await self._wait_for_started(session, machine_id)
                    elif current_state in ("stopped", "suspended", "created"):
                        restarted, _ = await self._bring_machine_to_started(session, machine_id)
                    else:
                        return {"success": False, "error": "Machine state not ready for restart"}
                    if restarted:
                        verified = await api.get_machine(session, machine_id)
                        if (not verified or verified.get("state") != "started"
                                or not _matches_workspace(verified, machine_id, volume_id, agent_id, user_id)):
                            return {"success": False, "error": "Cannot confirm restarted workspace"}
                        restarted = bool(tracked(supabase_client.table("daemon_machines").update(
                            {"status": "running", "updated_at": "now()"}
                        )).data)
                    return {"success": restarted, "action": "restarted"}

                elif action == "terminate":
                    current_state = machine.get("state")
                    if current_state != "stopped":
                        return {
                            "success": False,
                            "error": f"Machine must be stopped first. Current state: {current_state}",
                            "requires_stop": True
                        }
                    deleted = await api.delete_machine(session, machine_id)
                    if deleted:
                        if volume_id and self.app_name:
                            deleted_vol = await api.delete_volume(session, volume_id)
                            logger.info(f"Volume deletion: {deleted_vol}")
                            if not deleted_vol:
                                return {"success": False, "error": "Volume cleanup needs reconciliation"}
                        # Remove from tracking table
                        deleted = bool(tracked(supabase_client.table("daemon_machines").delete()).data)
                    return {"success": deleted, "action": "terminated"}

                else:
                    return {"success": False, "error": f"Unknown action: {action}"}

        except Exception as e:
            logger.error("Error controlling machine (%s): %s", action, type(e).__name__)
            return {"success": False, "error": "Cannot confirm daemon action"}

    async def _wait_for_started(self, session: aiohttp.ClientSession, machine_id: str) -> bool:
        if not self.api:
            return False
        api = self.api
        last_state: Optional[str] = None
        for _ in range(MACHINE_POLL_MAX_ATTEMPTS):
            await asyncio.sleep(MACHINE_POLL_INTERVAL)
            state = await api.get_machine_state(session, machine_id)
            last_state = state
            logger.info("[Fly.io] Machine %s state: %s", machine_id, state)
            if state == "started":
                return True
            if state in ("destroyed", None):
                logger.error(
                    "[Fly.io] Machine %s entered terminal/unavailable state while waiting to start: %s",
                    machine_id,
                    state,
                )
                return False
        logger.error(
            "[Fly.io] Machine %s did not reach started state within %ds (last_state=%s)",
            machine_id,
            MACHINE_POLL_MAX_ATTEMPTS * MACHINE_POLL_INTERVAL,
            last_state,
        )
        return False

    async def _wait_for_stopped(self, session: aiohttp.ClientSession, machine_id: str) -> bool:
        if not self.api:
            return False
        api = self.api
        last_state: Optional[str] = None
        for _ in range(MACHINE_POLL_MAX_ATTEMPTS):
            await asyncio.sleep(MACHINE_POLL_INTERVAL)
            state = await api.get_machine_state(session, machine_id)
            last_state = state
            logger.info("[Fly.io] Machine %s state: %s", machine_id, state)
            if state == "stopped":
                return True
            if state == "suspended":
                return True
            if state in ("destroyed", None):
                logger.error(
                    "[Fly.io] Machine %s entered terminal/unavailable state while waiting to stop: %s",
                    machine_id,
                    state,
                )
                return False
        logger.error(
            "[Fly.io] Machine %s did not reach stopped state within %ds (last_state=%s)",
            machine_id,
            MACHINE_POLL_MAX_ATTEMPTS * MACHINE_POLL_INTERVAL,
            last_state,
        )
        return False

    async def _wait_for_settled(
        self, session: aiohttp.ClientSession, machine_id: str
    ) -> Optional[str]:
        """Wait until the machine leaves replacing/stopping/restarting."""
        if not self.api:
            return None
        api = self.api
        state = await api.get_machine_state(session, machine_id)
        for _ in range(MACHINE_POLL_MAX_ATTEMPTS):
            if state not in MACHINE_TRANSITIONAL_STATES:
                return state
            logger.info("[Fly.io] Machine %s state: %s", machine_id, state)
            await asyncio.sleep(MACHINE_POLL_INTERVAL)
            state = await api.get_machine_state(session, machine_id)
        logger.warning(
            "[Fly.io] Machine %s still transitional after %ds (last_state=%s)",
            machine_id,
            MACHINE_POLL_MAX_ATTEMPTS * MACHINE_POLL_INTERVAL,
            state,
        )
        return state

    async def _bring_machine_to_started(
        self, session: aiohttp.ClientSession, machine_id: str
    ) -> tuple[bool, str]:
        """Start or wait for a machine to reach the started state."""
        if not self.api:
            return False, "Fly.io API client is not configured"

        state = await self.api.get_machine_state(session, machine_id)
        logger.info("[Fly.io] Bringing machine %s to started (current=%s)", machine_id, state)

        if state == "started":
            return True, ""
        if state in (None, "destroyed"):
            return False, f"Machine unavailable (state={state})"
        if state in MACHINE_TRANSITIONAL_STATES:
            state = await self._wait_for_settled(session, machine_id)
            if state in (None, "destroyed"):
                return False, f"Machine unavailable after transition (state={state})"
            if state == "started":
                return True, ""

        if state == "created":
            # Bootstrap updates often land here; flyd auto-starts with restart:always.
            # The /start API rejects created (HTTP 412), so wait or restart instead.
            if await self._wait_for_started(session, machine_id):
                return True, ""
            state = await self.api.get_machine_state(session, machine_id)
            if state == "started":
                return True, ""
            logger.info(
                "[Fly.io] Machine %s still %s after wait; trying restart API",
                machine_id,
                state,
            )
            if await self.api.restart_machine(session, machine_id):
                settled = await self._wait_for_settled(session, machine_id)
                if settled == "started" or await self._wait_for_started(session, machine_id):
                    return True, ""
            return False, "Machine did not reach started state after bootstrap refresh"

        if state in ("stopped", "suspended"):
            if not await self.api.start_machine(session, machine_id):
                return False, "Failed to start machine after bootstrap refresh"
            if await self._wait_for_started(session, machine_id):
                return True, ""
            return False, "Machine did not reach started state after bootstrap refresh"

        logger.warning(
            "[Fly.io] Machine %s unexpected state %s; attempting restart",
            machine_id,
            state,
        )
        if await self.api.restart_machine(session, machine_id):
            await self._wait_for_settled(session, machine_id)
            if await self._wait_for_started(session, machine_id):
                return True, ""
        return False, f"Failed to start machine from state {state}"

    async def _restart_machine_after_config_update(
        self, session: aiohttp.ClientSession, machine_id: str
    ) -> tuple[bool, str]:
        """Apply a bootstrap config update by restarting the machine safely."""
        if not self.api:
            return False, "Fly.io API client is not configured"

        state = await self.api.get_machine_state(session, machine_id)
        logger.info("[Fly.io] Machine %s state after bootstrap update: %s", machine_id, state)

        if state == "started":
            # Bootstrap was updated while running — restart to apply.
            if not await self.api.restart_machine(session, machine_id):
                if not await self.api.stop_machine(session, machine_id):
                    return False, "Failed to stop machine before bootstrap refresh"
                if not await self._wait_for_stopped(session, machine_id):
                    settled = await self._wait_for_settled(session, machine_id)
                    if settled not in ("stopped", "suspended", "created", "started"):
                        return False, "Machine did not stop before bootstrap refresh"

        settled = await self._wait_for_settled(session, machine_id)
        if settled in (None, "destroyed"):
            return False, f"Machine unavailable after bootstrap update (state={settled})"

        started, start_err = await self._bring_machine_to_started(session, machine_id)
        if not started:
            return False, start_err

        if not await self._wait_for_started(session, machine_id):
            return False, "Machine did not reach started state after bootstrap refresh"

        return True, ""

    async def stream_logs(self, config: RunConfig) -> AsyncGenerator[str, None]:
        if not self.api_token or not self.app_name or not self.api:
            yield sse_pack("error", "Fly.io is not configured. Set FLY_API_TOKEN and FLY_APP_NAME.")
            return

        user_id = config.env_vars.get("CHARM_USER_ID", "local")
        yield sse_pack("status", "Checking daemon agent status...")

        machine_id: Optional[str] = None
        volume_id: Optional[str] = None
        machine_just_provisioned = False
        db_status: Optional[str] = None

        if config.supabase_client:
            user_id = config.env_vars.get("CHARM_USER_ID", "local")
            try:
                machine_id, volume_id, db_status = self._load_daemon_record(config.supabase_client, config.agent_id, user_id)
            except RuntimeError:
                yield sse_pack("error", "Could not verify daemon record. Please retry.")
                return
            if machine_id and db_status not in ("running", "started", "stopped"):
                yield sse_pack("error", "Resume the paused agent first." if db_status == "paused" else "Cannot confirm daemon state.")
                return
            logger.info("[Fly.io] Loaded daemon record: machine=%s volume=%s", machine_id, volume_id)

        async with aiohttp.ClientSession() as session:
            if machine_id:
                machine = await self.api.get_machine(session, machine_id)
                if not machine or not _matches_workspace(machine, machine_id, volume_id, config.agent_id, user_id):
                    yield sse_pack("error", "Daemon workspace needs reconciliation")
                    return
                # Do not boot a stale image before checking the pinned release.
                if config.image and "@sha256:" in config.image and not _matches_image(machine, config.image):
                    yield sse_pack("error", "Daemon image requires a verified release change")
                    return
                state = machine.get("state")
                logger.info("[Fly.io] Existing machine %s is in state: %s", machine_id, state)

                if state == "started":
                    yield sse_pack("status", "Daemon agent is already running.")
                elif state in ("stopped", "suspended", "created"):
                    yield sse_pack("status", "Resuming daemon agent...")
                    started, start_err = await self._bring_machine_to_started(session, machine_id)
                    if not started:
                        yield sse_pack("error", f"Failed to start daemon machine: {start_err}")
                        return
                    yield sse_pack("status", "Waiting for daemon machine to boot...")
                elif state in ("stopping", "restarting", "replacing"):
                    # Machine is mid-transition (e.g. just finished an upgrade run).
                    # Wait for it to settle rather than treating it as gone and
                    # trying to create a new machine — which would fail with AlreadyExists.
                    yield sse_pack("status", "Waiting for daemon machine to finish transitioning...")
                    logger.info("[Fly.io] Machine %s is %s — waiting for it to settle.", machine_id, state)
                    await self._wait_for_settled(session, machine_id)
                    started, start_err = await self._bring_machine_to_started(session, machine_id)
                    if not started:
                        yield sse_pack("error", f"Daemon machine did not reach started state in time: {start_err}")
                        return
                else:
                    # Unknown state is not proof that a tracked workspace can be replaced.
                    yield sse_pack("error", "Cannot confirm daemon state. Please retry.")
                    return

            if not machine_id:
                if config.env_vars.get("CHARM_UPGRADE_SNAPSHOT_VERSION") or config.env_vars.get("CHARM_ROLLBACK_SNAPSHOT_PATH"):
                    yield sse_pack("error", "No existing daemon workspace to migrate")
                    return
                if not volume_id:
                    yield sse_pack("status", "Allocating persistent storage volume...")
                    volume_id, vol_err = await self.api.create_volume(session, config.agent_id, user_id)
                    if not volume_id:
                        yield sse_pack("error", f"Failed to allocate storage volume. {vol_err or ''}".strip())
                        return
                    logger.info("[Fly.io] Created volume: %s", volume_id)

                yield sse_pack("status", "Provisioning 24/7 daemon VM...")
                machine_id = await self.api.create_machine(session, config, volume_id, self._generate_bootstrap_script())
                if not machine_id:
                    yield sse_pack("error", "Failed to provision daemon machine.")
                    return

                if config.supabase_client:
                    user_id = config.env_vars.get("CHARM_USER_ID", "local")
                    try:
                        self._save_daemon_record(config.supabase_client, config.agent_id, user_id, machine_id, volume_id)
                    except RuntimeError:
                        yield sse_pack("error", "Daemon registration needs reconciliation")
                        return

                yield sse_pack("status", "Waiting for daemon machine to boot...")
                if not await self._wait_for_started(session, machine_id):
                    yield sse_pack("error", "Daemon machine did not reach started state in time.")
                    return
                machine_just_provisioned = True

            # Wait for the in-machine HTTP server to be healthy
            yield sse_pack("status", "Waiting for agent HTTP server to become ready...")
            if not await self._wait_for_health(session, machine_id):
                yield sse_pack("error", "Daemon agent HTTP server did not become ready in time.")
                return

            legacy_credentials = False
            outdated_handler = False
            machine = await self.api.get_machine(session, machine_id)
            if not machine or not _matches_workspace(machine, machine_id, volume_id, config.agent_id, user_id):
                yield sse_pack("error", "Daemon workspace needs reconciliation")
                return
            if config.image and "@sha256:" in config.image and not _matches_image(machine, config.image):
                yield sse_pack("error", "Daemon image requires a verified release change")
                return
            if not machine_just_provisioned:
                persisted = machine["config"].get("env") or {}
                legacy_credentials = len(machine_env(persisted)) != len(persisted)
                desired = config.env_vars.get("CHARM_INTERNAL_SECRET")
                current = persisted.get("RUNNER_DAEMON_SECRET") or persisted.get("CHARM_INTERNAL_SECRET")
                outdated_handler = persisted.get("CHARM_BOOTSTRAP_SCRIPT") != self._generate_bootstrap_script() or bool(
                    desired and (current != desired or persisted.get("CHARM_INTERNAL_SECRET", desired) != desired)
                )

            needs_handler_refresh = bool(
                legacy_credentials
                or outdated_handler
                or config.env_vars.get("CHARM_ROLLBACK_SNAPSHOT_PATH")
                or config.env_vars.get("CHARM_UPGRADE_SNAPSHOT_VERSION")
            )
            skip_refresh_for_fresh_upgrade = bool(
                machine_just_provisioned
                and config.env_vars.get("CHARM_UPGRADE_SNAPSHOT_VERSION")
                and not config.env_vars.get("CHARM_ROLLBACK_SNAPSHOT_PATH")
            )
            if skip_refresh_for_fresh_upgrade:
                logger.info(
                    "[Fly.io] Skipping bootstrap refresh for newly provisioned machine %s (upgrade snapshot via /job env)",
                    machine_id,
                )
            if needs_handler_refresh and not skip_refresh_for_fresh_upgrade:
                if config.env_vars.get("CHARM_ROLLBACK_SNAPSHOT_PATH"):
                    yield sse_pack("status", "Restoring workspace on daemon...")
                elif config.env_vars.get("CHARM_UPGRADE_SNAPSHOT_VERSION"):
                    yield sse_pack("status", "Preparing daemon for upgrade snapshot...")
                yield sse_pack("status", "Updating daemon handler...")
                refreshed, refresh_err = await self._refresh_daemon_bootstrap(session, machine_id, config)
                if not refreshed:
                    logger.error(
                        "[Fly.io] Daemon bootstrap refresh failed for %s: %s",
                        machine_id,
                        refresh_err,
                    )
                    yield sse_pack("error", f"Failed to refresh daemon handler: {refresh_err}")
                    return
                machine = await self.api.get_machine(session, machine_id)
                if (not machine or not _matches_workspace(machine, machine_id, volume_id, config.agent_id, user_id)
                        or (config.image and "@sha256:" in config.image and not _matches_image(machine, config.image))):
                    yield sse_pack("error", "Daemon workspace needs reconciliation")
                    return

            # Recheck ownership and pin the exact stopped record when resuming
            # an automatically stopped machine. A concurrent pause must win.
            if db_status == "stopped":
                try:
                    if config.supabase_client is None:
                        raise RuntimeError()
                    resumed = (config.supabase_client.table("daemon_machines")
                               .update({"status": "running", "updated_at": "now()"})
                               .eq("agent_id", config.agent_id).eq("user_id", user_id)
                               .eq("fly_machine_id", machine_id).eq("fly_volume_id", volume_id)
                               .eq("status", "stopped").execute())
                    if not resumed.data:
                        raise RuntimeError()
                except Exception:
                    yield sse_pack("error", "Cannot confirm resumed workspace")
                    return

            observer = getattr(config, "resource_observer", None)
            if observer is not None:
                try:
                    await observer("fly", self.app_name, machine_id, volume_id)
                except Exception:
                    yield sse_pack("error", "Cannot verify daemon resource assignment")
                    return
            # Provisioning, health checks and the observer can all outlive a
            # control request. Never dispatch with a superseded assignment.
            if config.supabase_client is not None:
                try:
                    current_machine, current_volume, current_status = self._load_daemon_record(
                        config.supabase_client, config.agent_id, user_id
                    )
                except RuntimeError:
                    yield sse_pack("error", "Could not verify daemon record. Please retry.")
                    return
                if ((current_machine, current_volume) != (machine_id, volume_id)
                        or current_status not in ("running", "started")):
                    yield sse_pack("error", "Daemon assignment changed. Check the agent status before retrying.")
                    return
            # Dispatch the job and stream results back
            if config.env_vars.get("CHARM_ROLLBACK_SNAPSHOT_PATH"):
                logger.info("[Fly.io] Dispatching rollback restore job to machine %s", machine_id)
                async for event in self._dispatch_job(session, machine_id, config):
                    yield event
                return

            yield sse_pack("status", "Running agent job on daemon...")
            async for event in self._dispatch_job(session, machine_id, config):
                yield event

    async def _refresh_daemon_bootstrap(
        self, session: aiohttp.ClientSession, machine_id: str, config: RunConfig
    ) -> tuple[bool, str]:
        if not self.api:
            return False, "Fly.io API client is not configured"

        bootstrap = self._generate_bootstrap_script()
        # Only refresh bootstrap env keys — merging full rollback env can exceed Fly limits.
        env_overrides: dict[str, str] = {}
        daemon_secret = (os.getenv("RUNNER_DAEMON_SECRET", "") or config.env_vars.get("CHARM_INTERNAL_SECRET", "")).strip()
        if daemon_secret:
            env_overrides["RUNNER_DAEMON_SECRET"] = daemon_secret

        updated = await self.api.update_machine_bootstrap(
            session,
            machine_id,
            env_overrides,
            bootstrap,
        )
        if not updated:
            return False, "Failed to update machine bootstrap config"

        restarted, restart_err = await self._restart_machine_after_config_update(session, machine_id)
        if not restarted:
            return False, restart_err

        if not await self._wait_for_health(session, machine_id):
            return False, "Daemon HTTP server did not become healthy after bootstrap refresh"

        return True, ""

    async def _dispatch_restore(
        self, session: aiohttp.ClientSession, machine_id: str, config: RunConfig
    ) -> AsyncGenerator[str, None]:
        """Stream SSE from POST /restore on the daemon machine."""
        url = f"https://{self.app_name}.fly.dev/restore"
        secret = os.getenv("RUNNER_DAEMON_SECRET", "") or config.env_vars.get("CHARM_INTERNAL_SECRET", "")
        headers = {
            "Content-Type": "application/json",
            "fly-force-instance-id": machine_id,
        }
        if secret:
            headers["X-Daemon-Secret"] = secret

        payload = {
            "workspace": config.env_vars.get("CHARM_WORKSPACE_DIR", "/workspace/agent_code"),
            "digest": config.env_vars.get("CHARM_BACKUP_DIGEST"),
            "snapshot_path": config.env_vars.get("CHARM_ROLLBACK_SNAPSHOT_PATH", ""),
        }
        job_timeout = aiohttp.ClientTimeout(total=config.timeout_seconds or 120)

        async def _stream_restore_events(resp: aiohttp.ClientResponse) -> AsyncGenerator[str, None]:
            buf = ""
            async for chunk in resp.content.iter_any():
                buf += chunk.decode("utf-8", errors="replace")
                while "\n\n" in buf:
                    event_block, buf = buf.split("\n\n", 1)
                    event_block = event_block.strip()
                    if event_block.startswith("data: "):
                        yield event_block + "\n\n"

        async with session.post(url, headers=headers, json=payload, timeout=job_timeout) as resp:
            if resp.status == 404:
                yield sse_pack("status", "Updating daemon restore support...")
                refreshed, refresh_err = await self._refresh_daemon_bootstrap(session, machine_id, config)
                if not refreshed:
                    logger.error(
                        "[Fly.io] Daemon bootstrap refresh failed for %s: %s",
                        machine_id,
                        refresh_err,
                    )
                    yield sse_pack("error", f"Failed to refresh daemon for workspace restore: {refresh_err}")
                    return
                async with session.post(url, headers=headers, json=payload, timeout=job_timeout) as retry_resp:
                    if retry_resp.status != 200:
                        text = await retry_resp.text()
                        yield sse_pack("error", f"Daemon restore dispatch failed ({retry_resp.status}): {text[:200]}")
                        return
                    async for event in _stream_restore_events(retry_resp):
                        yield event
                return

            if resp.status != 200:
                text = await resp.text()
                yield sse_pack("error", f"Daemon restore dispatch failed ({resp.status}): {text[:200]}")
                return

            async for event in _stream_restore_events(resp):
                yield event

    async def activate_release(self, session, machine_id, secret, image, claim, url):
        """Refresh the handler, verify durable state and attest the target after a fresh boot."""
        if not self.api or not secret or not url or "@sha256:" not in image:
            raise RuntimeError("Incomplete daemon release configuration")
        bootstrap = self._generate_bootstrap_script()
        headers = {"fly-force-instance-id": machine_id, "X-Daemon-Secret": secret}

        async def probe(target):
            async with session.post(
                f"https://{self.app_name}.fly.dev/release", headers=headers,
                json={"workspace": claim["workspace"], "adapter": claim["adapter"], **target},
                allow_redirects=False, timeout=aiohttp.ClientTimeout(total=100),
            ) as response:
                if response.status != 200:
                    raise RuntimeError("Daemon release verification failed")
                return await response.json()

        machine = await self.api.get_machine(session, machine_id)
        if not machine:
            raise RuntimeError("Missing daemon machine")
        if machine.get("config", {}).get("env", {}).get("CHARM_BOOTSTRAP_SCRIPT") != bootstrap:
            if not await self.api.update_machine_bootstrap(session, machine_id, {"RUNNER_DAEMON_SECRET": secret}, bootstrap):
                raise RuntimeError("Could not refresh daemon")
            ok, _ = await self._restart_machine_after_config_update(session, machine_id)
            if not ok or not await self._wait_for_health(session, machine_id):
                raise RuntimeError("Daemon not ready")
        before = await probe({})
        nonce = os.urandom(16).hex()
        if not await self.api.update_machine_bootstrap(
            session, machine_id, {"RUNNER_DAEMON_SECRET": secret, "CHARM_RELEASE_BOOT": nonce}, bootstrap, image=image
        ):
            raise RuntimeError("Could not bind daemon runtime")
        ok, _ = await self._restart_machine_after_config_update(session, machine_id)
        if not ok or not await self._wait_for_health(session, machine_id):
            raise RuntimeError("Restart failed")
        machine = await self.api.get_machine(session, machine_id)
        if not machine or not _matches_image(machine, image):
            raise RuntimeError("Unexpected daemon image")
        after = await probe({"bundle_url": url})
        if (after.get("boot") != nonce or not before.get("state") or before["state"] != after.get("state")
                or after.get("digest") != claim["digest"] or after.get("version") != claim["version"]):
            raise RuntimeError("Daemon state or version mismatch")

    async def _wait_for_health(self, session: aiohttp.ClientSession, machine_id: str) -> bool:
        """Poll the machine's /health endpoint until it returns 200 or we time out."""
        url = f"https://{self.app_name}.fly.dev/health"
        headers = {"fly-force-instance-id": machine_id}
        timeout = aiohttp.ClientTimeout(total=5)
        last_error: Optional[str] = None
        last_status: Optional[int] = None
        for attempt in range(MACHINE_HEALTH_MAX_ATTEMPTS):
            await asyncio.sleep(MACHINE_HEALTH_POLL_INTERVAL)
            try:
                async with session.get(url, headers=headers, timeout=timeout) as resp:
                    last_status = resp.status
                    if resp.status == 200:
                        logger.info("[Fly.io] Machine %s health OK on attempt %d", machine_id, attempt + 1)
                        return True
                    last_error = (await resp.text())[:200]
            except Exception as exc:
                last_error = str(exc)
                logger.warning(
                    "[Fly.io] Health poll attempt %d for %s (%s): %s",
                    attempt + 1,
                    machine_id,
                    url,
                    exc,
                )
        logger.error(
            "[Fly.io] Machine %s health timed out after %ds (url=%s, last_status=%s, last_error=%s). "
            "Confirm Fly app exists (`fly apps list`), machines are running (`fly machine list -a %s`), "
            "and the runtime image starts the daemon HTTP server on port %d.",
            machine_id,
            MACHINE_HEALTH_MAX_ATTEMPTS * MACHINE_HEALTH_POLL_INTERVAL,
            url,
            last_status,
            last_error,
            self.app_name,
            DAEMON_AGENT_PORT,
        )
        return False

    async def _dispatch_job(
        self, session: aiohttp.ClientSession, machine_id: str, config: RunConfig
    ) -> AsyncGenerator[str, None]:
        """POST the job to the daemon agent server and yield SSE events back."""
        url = f"https://{self.app_name}.fly.dev/job"
        secret = os.getenv("RUNNER_DAEMON_SECRET", "") or config.env_vars.get("CHARM_INTERNAL_SECRET", "")
        headers = {
            "Content-Type": "application/json",
            "fly-force-instance-id": machine_id,
        }
        if secret:
            headers["X-Daemon-Secret"] = secret

        # Extract the user message from the input payload.
        # Agents may use different keys ("message", "input", "task", etc.) depending
        # on how their charm.yaml interface is defined.  Mirror the same key-priority
        # logic used by openclaw.py's invoke() method so the daemon always gets a
        # non-empty message regardless of which key the UI sends.
        _SKIP_KEYS = {"__charm_thread_id__", "__charm_state__"}
        message = (
            config.input_payload.get("message")
            or config.input_payload.get("input", "")
        )
        for _k, _v in config.input_payload.items():
            if _k not in _SKIP_KEYS and _k not in ("message", "input") and isinstance(_v, str) and _v:
                message += f"\n\n[{_k}]: {_v}"
        message = message.strip()

        workspace = config.env_vars.get("CHARM_WORKSPACE_DIR", "/workspace/agent_code")
        bundle_url = config.env_vars.get("CHARM_BUNDLE_SUPABASE_URL", "")

        # Forward essential env vars (API keys + Charm config) to the machine process
        forward_env = {
            k: v
            for k, v in config.env_vars.items()
            if k not in {"CHARM_INTERNAL_SECRET", "CHARM_DAEMON_ROOT"} and (k.startswith("OPENROUTER_")
            or k.startswith("ANTHROPIC_")
            or k.startswith("OPENAI_")
            or k.startswith("CHARM_")
            or k.endswith("_ACCESS_TOKEN"))
        }

        payload = {
            "run_id": config.run_id,
            "message": message,
            "input": config.input_payload,
            "workspace": workspace,
            "agent": "main",
            "bundle_url": bundle_url,
            "env": forward_env,
        }

        job_timeout = aiohttp.ClientTimeout(
            total=config.timeout_seconds or 3600,
            connect=30,
            sock_connect=30,
        )
        try:
            self._running_jobs[config.run_id] = (machine_id, secret)
            logger.info("[Fly.io] POST %s machine=%s rollback=%s", url, machine_id, bool(forward_env.get("CHARM_ROLLBACK_SNAPSHOT_PATH")))
            async with session.post(
                url, headers=headers, json=payload, timeout=job_timeout
            ) as resp:
                if resp.status != 200:
                    yield sse_pack("error", f"Daemon job dispatch failed ({resp.status})")
                    return

                # Stream SSE events, buffering across chunk boundaries
                buf = ""
                async for chunk in resp.content.iter_any():
                    buf += chunk.decode("utf-8", errors="replace")
                    while "\n\n" in buf:
                        event_block, buf = buf.split("\n\n", 1)
                        event_block = event_block.strip()
                        if event_block.startswith("data: "):
                            yield event_block + "\n\n"

        except asyncio.TimeoutError:
            yield sse_pack("error", "Daemon agent job timed out.")
        except Exception as exc:
            logger.error("[Fly.io] Job dispatch error (%s)", type(exc).__name__)
            yield sse_pack("error", "Daemon dispatch failed")
        finally:
            self._running_jobs.pop(config.run_id, None)

    async def cancel(self, run_id: str) -> bool:
        target = self._running_jobs.get(run_id)
        if target is None or not target[1]:
            return False
        machine_id, secret = target
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.post(
                f"https://{self.app_name}.fly.dev/cancel",
                headers={"fly-force-instance-id": machine_id, "X-Daemon-Secret": secret},
                json={"run_id": run_id},
            ) as response:
                if response.status != 200:
                    return False
                data = await response.json()
                return data.get("status") == "cancelled"

    async def cleanup(self, run_id: str):
        pass
