# One hosted tool operation

Use the candidate SDK inside a custom job approved for the selected provider,
payer and Agent release. The Runner supplies a temporary session. Never pass
a provider key. A local shell without a managed session will stop before dispatch.

Choose **one** command, using a new UUID4 saved with the intended operation.
The identifiers below are examples. Use only non-sensitive data. The two page
examples require the exact URL to be approved.

```sh
python run.py tavily "Python documentation" 25a6663b-c887-41dc-b4ec-44cff364a1c9
python run.py brave "Python documentation" c5b6bb41-bb0d-4656-b250-69b1e5ac4254
python run.py serper "Python documentation" d1c9b7d1-fdf2-4f65-9659-97950f8981d8
python run.py firecrawl https://example.org/ 736e5664-a4d1-409f-85cc-2819edddb2ce
python run.py browserless https://example.org/ bea2d245-ecea-4247-94ce-9dca2224f096
python run.py jigsawstack "Helpful guide" 4dc56bb2-9b1e-4686-9b6d-9d28fa030e4c
```

Output is the number of search results, page characters or sentiment fields.
If the outcome is uncertain, check the operation in usage history. Do not
resubmit with a different ID. A funded call can reserve credits. A preview
does not spend wallet credits. See [tool availability](../../docs/platform/keys.mdx#tool-availability).
