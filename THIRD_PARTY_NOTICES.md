# Third-party components

GB Standards Library is released under AGPL-3.0-only. Third-party copyrights remain with their respective owners. Collected license texts are in `licenses/`; resolved Python package versions are recorded in `dependencies.json`.

| Component | Version | License / upstream source |
|---|---|---|
| Python | 3.13.9 | PSF; https://www.python.org/downloads/source/ |
| Tcl/Tk | 8.6 | Tcl/Tk license; https://www.tcl.tk/software/tcltk/ |
| PyMuPDF / MuPDF | 1.27.2.2 | AGPLv3; https://github.com/pymupdf/PyMuPDF/tree/1.27.2.2 |
| ddddocr (including bundled OCR models) | 1.6.1 | MIT; https://github.com/sml2h3/ddddocr |
| ONNX Runtime | 1.24.4 | MIT; https://github.com/microsoft/onnxruntime/tree/v1.24.4 |
| NumPy | 2.3.5 | BSD-3-Clause; https://github.com/numpy/numpy/tree/v2.3.5 |
| Pillow | 12.1.1 | HPND; https://github.com/python-pillow/Pillow/tree/12.1.1 |
| OpenCV Python | 4.13.0.92 | Apache-2.0 and included third-party notices; https://github.com/opencv/opencv-python |
| Beautiful Soup | 4.14.3 | MIT; https://www.crummy.com/software/BeautifulSoup/ |
| openpyxl | 3.1.5 | MIT; https://openpyxl.readthedocs.io/ |
| PyInstaller bootloader | 6.22.3 | GPL with bootloader exception; https://github.com/pyinstaller/pyinstaller/tree/v6.22.3 |

Other transitive dependencies and their license files are retained under `licenses/`. The binary distribution includes runtime DLLs and model data; do not remove their license notices when redistributing. The application source and build scripts accompany the same release tag. This project does not modify the third-party PDF/OCR engines.
