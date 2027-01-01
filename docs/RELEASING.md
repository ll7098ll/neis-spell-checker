# Windows 배포와 검증

현재 공개 버전은 **v0.5.3 UI2**입니다. 이 버전의 실행 파일은 미서명입니다. v0.5.4에서는 SignPath Foundation의 무료 서명 지원을 받기 위한 절차를 진행 중입니다. [Code signing policy](../CODE_SIGNING.md)에서 서명 대상과 담당자를 확인할 수 있습니다.

## 다운로드한 파일 확인하기

[v0.5.3 릴리스](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3)에서 [Windows x64 ZIP](https://github.com/ll7098ll/neis-spell-checker/releases/download/v0.5.3/neis-spell-checker-v0.5.3-UI2-win-x64.zip)과 [SHA256SUMS.txt](https://github.com/ll7098ll/neis-spell-checker/releases/download/v0.5.3/SHA256SUMS.txt)를 받습니다. GitHub에서 자동으로 제공하는 Source code 압축 파일은 개발용입니다.

다운로드한 폴더에서 PowerShell을 열고 아래 결과를 `SHA256SUMS.txt` 첫 줄과 비교하세요. 대소문자는 구분하지 않습니다. 압축을 푼 폴더에서 실행 파일에도 같은 명령을 사용해 두 번째 줄과 비교할 수 있습니다.

```powershell
Get-FileHash -Algorithm SHA256 .\neis-spell-checker-v0.5.3-UI2-win-x64.zip
Get-Content -Encoding UTF8 .\SHA256SUMS.txt
```

값이 다르면 실행을 보류하고 릴리스 버전과 파일명을 다시 확인합니다. 이 파일은 내려받은 파일의 내용이 배포본과 같은지 비교할 때 사용합니다.

## Windows 빌드 검사

[Windows build check](https://github.com/ll7098ll/neis-spell-checker/actions/workflows/build.yml)는 `main`에 반영한 커밋, 풀 리퀘스트, `v`로 시작하는 태그 또는 수동 실행을 검사합니다. GitHub에서 제공하는 Windows x64 환경에서 아래 절차를 실행합니다. 결과는 실행 로그와 해시로 남습니다. 검수용 EXE와 ZIP은 외부에 업로드하지 않습니다. 워크플로에는 서명 요청, 비밀 키 또는 릴리스 게시 단계가 없습니다.

로컬에서는 새 작업 폴더에서 PowerShell 7을 열고 [소스 저장소](https://github.com/ll7098ll/neis-spell-checker) 루트로 이동합니다. 자동 빌드 기준은 Python 3.12.13 x64와 uv 0.11.19입니다. 실제 학생 문서나 개인 설정은 작업 폴더에 두지 마세요. 각 명령이 성공했을 때만 다음 단계로 진행합니다.

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
uv sync --locked --group dev --python 3.12.13
.\.venv\Scripts\python.exe -m pytest -q tests --ignore=tests/test_e2e_hancom.py --ignore=tests/test_e2e_nocom.py
.\build_exe.ps1 -PublicBuild
.\tools\verify_windows_build.ps1
.\.venv\Scripts\python.exe tools/package_release.py --output build/package-check
```

1. `pyproject.toml`의 버전을 기준으로 EXE의 제품 정보와 기본 파일명을 만듭니다. 앱의 버전과 태그가 해당 버전에 맞는지 확인합니다. v0.5.4의 결과 파일은 `dist_onefile/학교생활기록부_점검기_v0.5.4_UI2.exe`입니다. 같은 이름의 파일을 덮어쓰지 않습니다. 개발용 파일은 `-ReleaseName`으로 별도 이름을 지정할 수 있습니다.
2. `-PublicBuild`는 선택적 [한글 자동화 보안 모듈](../assets/README.md)이 있으면 빌드를 중단합니다. 검증 스크립트는 기본 파일명의 제품명, 개발자, 원본 파일명과 버전을 확인합니다.
3. `tools/package_release.py --inspect-only`가 PyInstaller 내부 경로와 기본 사전 두 개를 확인합니다. 설정, 로그, 학생 문서 형식이나 한컴 보안 DLL을 발견하면 중단합니다. 파일명과 형식에 기반한 검사이므로 문서와 화면 예시에도 가상 자료만 사용했는지 직접 검토합니다.
4. `--self-test-gui`로 첫 창과 아이콘을 화면에 표시하지 않고 확인합니다. 한글이 설치된 PC에서 하는 두 연동 시험은 별도입니다. [기존 검수 기록](VERIFICATION.md)에서 범위를 확인하세요.
5. `build/package-check`에 검수용 ZIP과 `SHA256SUMS.txt`를 만듭니다. 이 폴더는 정식 배포 경로와 분리합니다. 동일한 패키지가 이미 있으면 새 출력 폴더를 지정하세요.

## 향후 서명 승인 후 배포 절차

아래는 재단이 프로젝트를 승인하고 연동을 완료한 이후에 적용할 절차입니다. 현재 패키지 도구에는 서명 기능이 없으며 미서명 파일도 검수할 수 있습니다.

1. 검토한 커밋과 연결된 GitHub 호스팅 빌드의 검사 결과를 확인합니다. 서명을 요청할 때는 해당 빌드의 점검기 EXE만 사용합니다. 매번 담당자가 서명 요청을 수동 승인합니다.
2. 반환된 EXE의 Authenticode 서명과 예상 게시자, 타임스탬프를 검증합니다. 검증에 실패하면 배포를 중단합니다. 다시 빌드하지 않고 같은 서명본으로 구성 검사와 GUI 시험을 반복합니다.
3. 검증한 EXE 경로를 `tools/package_release.py --exe`에 전달합니다. 서명 후 생성한 확인값을 사용합니다. 스마트 앱 컨트롤이 켜진 Windows 11에서 내려받은 ZIP을 풀고 가상의 학생 자료로 한글 연동, 사본 저장과 원본 보존을 확인합니다.
4. GitHub 릴리스 본문에 [Code signing policy](../CODE_SIGNING.md) 링크와 실제 서명 상태를 명시합니다. 서명된 버전에는 재단의 공식 표기를 넣습니다.

- 패키징은 검수한 실행 파일과 같은 가상 환경에서 수행합니다. 기본 사전 두 개를 대조하고 개인 설정, 학생 문서 형식, 한컴 보안 DLL이 실행 파일에 들어간 경우 중단합니다. 지정한 안내서, 예시 화면, 아이콘과 라이브러리 고지만 추가합니다.
- 기본 출력 폴더는 `dist_onefile/v<버전>/`입니다. ZIP 파일 목록과 CRC를 검사하고 압축 안의 실행 파일 해시를 원래 실행 파일과 대조합니다. 결과 폴더를 바꾸려면 `--output`을 지정합니다. ZIP 안의 실행 파일 이름은 표준 이름으로 고정됩니다.
- 배포 전에는 실행 파일 버전, 문서에 적힌 버전과 검수 결과, 변경 이력, ZIP 안의 안내서와 그림을 확인합니다. 서명이나 재빌드 등으로 실행 파일이 바뀌면 재검수하고 새 해시를 기록합니다.
- Git에는 소스와 문서를 반영합니다. 검수한 커밋에 버전 태그를 연결하고 ZIP 및 확인값 파일을 같은 GitHub Release에 첨부합니다. 공개 후 자산 이름, 용량, SHA-256 및 링크를 확인합니다.
