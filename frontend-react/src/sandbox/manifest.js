// The exact Pyodide files the sandbox may load. The browser compares every download with its SHA-256
// (base64, the form that fetch's `integrity` option takes) and refuses a file that differs.
export const PYODIDE_VERSION = "314.0.8";
export const FILES = {
  "pyodide.mjs": "sha256-G7jMFPlAWqp81OAMEu3QqFOd6cwCZhjW7lqWY/Nn3HA=",
  "pyodide.asm.mjs": "sha256-IlFLi+aYDiigLIsdY4fOjf5mb8Tt+NVHz/Xc4p/02XI=",
  "pyodide.asm.wasm": "sha256-4U1JzsqbSg4nTqkY86iY3i04gLblVzps/hoiZ+zHAyk=",
  "python_stdlib.zip": "sha256-K9M5ShRb+75bvJ2darkTaru5hsb+9sFCs6KWIieqXCg=",
};
