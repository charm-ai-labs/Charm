"""Issue a short-lived Cloud Storage credential for just one job."""
import re
from pathlib import Path
from uuid import UUID

from google.auth import default, downscoped
from google.auth.transport.requests import Request

from .base import RunConfig


def identity(project):
    if not re.fullmatch(r"[a-z][a-z0-9-]+", project or ""):
        raise ValueError("Invalid project")
    return f"agent-workspace-sandbox@{project}.iam.gserviceaccount.com"


def boundary(bucket, config: RunConfig):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]+", bucket or ""):
        raise ValueError("Invalid bucket")
    env = config.env_vars
    root = f"//storage.googleapis.com/projects/_/buckets/{bucket}"
    resource = f"projects/_/buckets/{bucket}/objects/"
    rules = []

    def grant(role, expression):
        rules.append(downscoped.AccessBoundaryRule(
            root, ["inRole:roles/storage." + role], downscoped.AvailabilityCondition(expression)
        ))

    ws = Path(env["CHARM_WORKSPACE_DIR"])
    thread = ws.name if ws.name == "default_thread" else str(UUID(ws.name))
    prefix = f"{UUID(env['CHARM_USER_ID'])}/{UUID(config.agent_id)}/{thread}/"
    if env["CHARM_WORKSPACE_DIR"] != "/workspace/" + prefix.rstrip("/"):
        raise ValueError("Wrong workspace")
    if env.get("CHARM_MEMORY_PROVIDER", "local") == "local":
        grant("objectUser", f"resource.name.startsWith('{resource}{prefix}') || "
              f"api.getAttribute('storage.googleapis.com/objectListPrefix', '').startsWith('{prefix}')")
    bundle = env.get("CHARM_BUNDLE_GCS_PATH")
    if bundle:
        path = f"runner-bundles/{UUID(Path(bundle).parent.name)}/bundle.tar.gz"
        if bundle != "/workspace/" + path:
            raise ValueError("Invalid bundle path")
        grant("objectViewer", f"resource.name == '{resource}{path}'")
    if not rules:
        raise ValueError("No workspace or bundle")
    return downscoped.CredentialAccessBoundary(rules=rules)


def job_storage(bucket, config):
    scope = boundary(bucket, config)
    source, _ = default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials = downscoped.Credentials(source, scope)
    credentials.refresh(Request())
    if not credentials.token:
        raise RuntimeError("Missing scoped storage access")
    return {"CHARM_SCOPED_STORAGE": credentials.token, "CHARM_SCOPED_BUCKET": bucket}
