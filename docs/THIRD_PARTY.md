# 배포 구성 요소

점검기 자체 코드의 [MIT 라이선스](../LICENSE)와 아래 구성 요소의 라이선스는 별도로 적용됩니다. ZIP의 `LICENSE`와 `CODE_SIGNING.md`에는 프로젝트의 사용 조건과 [코드 서명 정책](../CODE_SIGNING.md)이 들어 있습니다. v0.5.4부터 이 두 문서를 포함합니다.

Windows용 ZIP의 `licenses/versions.txt`에 패키징에 사용한 환경의 버전을 기록했습니다. `licenses/`에는 Python 및 각 패키지에 함께 제공된 저작권 표시, 라이선스와 고지가 있습니다. 개발 환경의 정확한 의존성 버전은 [uv.lock](https://github.com/ll7098ll/neis-spell-checker/blob/v0.5.3/uv.lock)을 참조하세요.

| 구성 요소 | 사용처 | 소스 또는 배포처 |
|---|---|---|
| CPython 3.12.13 | 실행 환경 | [Python](https://www.python.org/downloads/release/python-31213/) |
| PySide6 · Shiboken6 · Qt 6.12.1 | 창, 문서 표시, 인쇄, 텍스트 PDF 읽기 | [Qt for Python](https://code.qt.io/cgit/pyside/pyside-setup.git/) · [Qt 소스](https://download.qt.io/archive/qt/6.12/6.12.1/single/) |
| Kiwi · kiwipiepy · kiwipiepy_model | 한국어 로컬 분석과 모델 | [Kiwi](https://github.com/bab2min/Kiwi) · [kiwipiepy](https://github.com/bab2min/kiwipiepy) |
| NumPy · tqdm · colorama | 분석기 의존성 | [NumPy](https://numpy.org/) · [tqdm](https://github.com/tqdm/tqdm) · [colorama](https://github.com/tartley/colorama) |
| lxml · openpyxl · et_xmlfile | HWPX 내부 XML, Excel 읽기·쓰기 | [lxml](https://lxml.de/) · [openpyxl](https://pypi.org/project/openpyxl/) · [et_xmlfile](https://pypi.org/project/et-xmlfile/) |
| pywin32 · comtypes · uiautomation | Windows 및 한글 연동 | [pywin32](https://github.com/mhammond/pywin32) · [comtypes](https://github.com/enthought/comtypes) · [uiautomation](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows) |
| PyInstaller | Windows 단일 실행 파일 빌드 및 부트로더 | [PyInstaller](https://github.com/pyinstaller/pyinstaller) |

Qt와 PySide6의 LGPL 고지에 해당하는 [GNU LGPL v3](../tools/licenses/LGPL-3.0-only.txt)와 [GNU GPL v3](../tools/licenses/GPL-3.0-only.txt) 전문을 포함합니다. 원문은 [Qt Base의 라이선스 디렉터리](https://github.com/qt/qtbase/tree/dev/LICENSES)에서 가져왔습니다. 이 고지는 각 구성 요소에 해당합니다. Qt 라이브러리를 교체해 사용하려면 [공개 소스](https://github.com/ll7098ll/neis-spell-checker/tree/v0.5.3)에서 호환되는 Qt 및 PySide6 의존성을 준비하고 [빌드 절차](RELEASING.md)에 따라 실행 파일을 다시 만들 수 있습니다.

한컴오피스 한글과 한컴 파일 경로 확인용 DLL은 이 배포 ZIP에 포함하지 않았습니다. 한글 연동은 사용자 PC에 설치된 한글을 사용합니다. [자동화 모듈 안내](../assets/README.md)를 확인하세요.
