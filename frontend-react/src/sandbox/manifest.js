// The exact Pyodide files the sandbox may load. The browser compares every download with its SHA-256
// (base64, the form that fetch's `integrity` option takes) and refuses a file that differs.
export const PYODIDE_VERSION = "314.0.8";
export const FILES = {
  "pyodide.mjs": "sha256-G7jMFPlAWqp81OAMEu3QqFOd6cwCZhjW7lqWY/Nn3HA=",
  "pyodide.asm.mjs": "sha256-IlFLi+aYDiigLIsdY4fOjf5mb8Tt+NVHz/Xc4p/02XI=",
  "pyodide.asm.wasm": "sha256-4U1JzsqbSg4nTqkY86iY3i04gLblVzps/hoiZ+zHAyk=",
  "python_stdlib.zip": "sha256-K9M5ShRb+75bvJ2darkTaru5hsb+9sFCs6KWIieqXCg=",
};

// The extra packages, by the name that Python code imports. A run gets only those that its code mentions.
// The wheels are those of the Pyodide release above. `needs` is what a package cannot work without.
export const PACKAGES = {
  numpy: {
    file: "numpy-2.4.6-cp314-cp314-pyemscripten_2026_0_wasm32.whl",
    integrity: "sha256-opLB9dfYoiCM1elPxGdgTBMcq80vwU/tbu/eEh5/q98=",
    version: "2.4.6",
    needs: [],
  },
  pandas: {
    file: "pandas-3.0.2-cp314-cp314-pyemscripten_2026_0_wasm32.whl",
    integrity: "sha256-Rf9XdyzC82aoWCx9MJfMTmZ2NC7NWjwIGEpDRi1aAq4=",
    version: "3.0.2",
    needs: ["numpy", "dateutil", "pytz", "tzdata"],
  },
  dateutil: {
    file: "python_dateutil-2.9.0.post0-py2.py3-none-any.whl",
    integrity: "sha256-mxM2Xt+cGI9XC6+cVAu7MCmtoqLay5aUs2WZQWk+6eU=",
    version: "2.9.0.post0",
    needs: ["six"],
  },
  six: {
    file: "six-1.17.0-py2.py3-none-any.whl",
    integrity: "sha256-IoxQ9zqnrd8sLM8pecJWgCpZq2nK2BUrMblEPMgUD0I=",
    version: "1.17.0",
    needs: [],
  },
  pytz: {
    file: "pytz-2026.1.post1-py2.py3-none-any.whl",
    integrity: "sha256-uCSdZFAUbgth5tcQ3ALrs1qQR5bEwvl/6H1KxYcts2o=",
    version: "2026.1.post1",
    needs: [],
  },
  tzdata: {
    file: "tzdata-2025.3-py2.py3-none-any.whl",
    integrity: "sha256-nOZp9PB1hDx/9qPz3DBuuvpQRxfse+tqoiM2k3It3Pw=",
    version: "2025.3",
    needs: [],
  },
};
