# Python sandbox attack page

`attack.html` runs normal Python and attacks through the real `runPython`, in a real browser, against the real app
with a throwaway database and a fake model (`server.py`).

- Build first: `npm ci && npm run build` in `frontend-react`.
- Without a window: set `SOVEREIGN_ATTACKS=browser` and run `pytest tests/browser_sandbox`.
- To watch: `python tests/browser_sandbox/server.py [port]`, then open http://127.0.0.1:5192/attack.html and wait for
  "Finished", about two minutes. `?only=text` runs only the cases whose name contains the text.

After changing the script in `public/sandbox.html`, put its new hash in the policy of that page;
`test_sandbox_files.py` shows the expected value.
