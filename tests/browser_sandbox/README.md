# Python sandbox attack page

`attack.html` runs normal Python and attacks through the real `runPython`, in a real browser.

1. `npm run build` in `frontend-react` (without a build the server uses `public/`).
2. `python tests/browser_sandbox/server.py [port]`, then open http://127.0.0.1:5192/ and wait for "Finished".
   It takes about two minutes. `?only=text` runs only the cases whose name contains the text.
3. Repeat with `--meta-only`: the policy inside the page must be enough without the server's headers.

After changing the script in `public/sandbox.html`, put its new hash in the policy of that page;
`pytest tests/browser_sandbox` shows the expected value.
