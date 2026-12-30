# Windows 배포와 검증

## 다운로드한 파일 확인하기

[v0.5.3 릴리스](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3)에서 [Windows x64 ZIP](https://github.com/ll7098ll/neis-spell-checker/releases/download/v0.5.3/neis-spell-checker-v0.5.3-UI2-win-x64.zip)과 [SHA256SUMS.txt](https://github.com/ll7098ll/neis-spell-checker/releases/download/v0.5.3/SHA256SUMS.txt)를 받습니다. GitHub에서 자동으로 제공하는 Source code 압축 파일은 개발용입니다.

다운로드한 폴더에서 PowerShell을 열고 아래 결과를 `SHA256SUMS.txt` 첫 줄과 비교하세요. 대소문자는 구분하지 않습니다. 압축을 푼 폴더에서 실행 파일에도 같은 명령을 사용해 두 번째 줄과 비교할 수 있습니다.

```powershell
Get-FileHash -Algorithm SHA256 .\neis-spell-checker-v0.5.3-UI2-win-x64.zip
Get-Content -Encoding UTF8 .\SHA256SUMS.txt
```

값이 다르면 실행을 보류하고 릴리스 버전과 파일명을 다시 확인합니다. 이 파일은 내려받은 파일의 내용이 배포본과 같은지 비교할 때 사용합니다.

## 소스에서 빌드하기

Windows x64, Python 3.12, uv, PowerShell을 사용합니다. 의존성을 처음 준비할 때는 다운로드가 필요할 수 있습니다. [소스 저장소](https://github.com/ll7098ll/neis-spell-checker) 루트에서 다음 명령을 실행합니다.

```powershell
uv sync --locked --group dev
uv lock --check
uv run --locked python -m pytest -q tests --ignore=tests/test_e2e_hancom.py --ignore=tests/test_e2e_nocom.py
.\build_exe.ps1
```

기본 빌드 이름은 `학교생활기록부_점검기_v0.5.3_UI2.exe`입니다. 빌드 스크립트는 같은 이름의 파일을 덮어쓰지 않습니다. 개발용 이름을 바꾸려면 `-ReleaseName`에 확장자를 제외한 이름을 지정합니다. 공개용 빌드 전에 [한글 자동화 보안 모듈](../assets/README.md)이 `assets` 폴더에 없는지 확인하세요.

## 실행 파일을 검수하고 묶기

```powershell
$exe = Resolve-Path '.\dist_onefile\학교생활기록부_점검기_v0.5.3_UI2.exe'
$process = Start-Process -FilePath $exe.Path -ArgumentList '--self-test-gui' -WindowStyle Hidden -PassThru -Wait
if ($process.ExitCode -ne 0) { throw 'GUI 초기화 또는 아이콘 검사 실패' }
uv run --locked python -m pytest -q tests/test_contact.py
```

실행 파일의 자체 시험은 첫 창과 아이콘을 그려 봅니다. `tests/test_contact.py`는 **문의**에서 GitHub 프로필, 저장소 이슈, 이메일 주소를 오프라인으로 확인하고 복사할 수 있는지 점검합니다. 외부 앱과 클립보드를 시험용 함수로 대체해 고정된 주소만 전달되는지 확인합니다. 메일을 보내거나 이슈를 등록하지 않습니다.

[v0.5.3 검수 범위](VERIFICATION.md) · [v0.5.2 한글 2024 사본 열기와 화면 검수](https://github.com/ll7098ll/neis-spell-checker/blob/v0.5.2/docs/VERIFICATION.md) · [v0.5.1 한글 변경 내용 수락·거부 시험](https://github.com/ll7098ll/neis-spell-checker/blob/v0.5.1/docs/VERIFICATION.md)

검수한 실행 파일과 안내서를 준비한 뒤 아래 명령으로 배포 파일을 만듭니다.

```powershell
uv run --locked python tools/package_release.py
```

- 패키징은 검수한 실행 파일과 같은 가상 환경에서 수행합니다. 기본 사전 두 개를 대조하고 개인 설정, 학생 문서 형식, 한컴 보안 DLL이 실행 파일에 들어간 경우 중단합니다. 지정한 안내서, 예시 화면, 아이콘과 라이브러리 고지만 추가합니다.
- `dist_onefile/v0.5.3/`에 ZIP과 `SHA256SUMS.txt`를 만듭니다. ZIP 파일 목록과 CRC를 검사하고 압축 안의 실행 파일 해시를 원래 실행 파일과 대조합니다. 결과 폴더를 바꾸려면 `--output`을 지정합니다. `--exe`로 검수한 빌드 경로를 바꿀 수 있으며 ZIP 안의 실행 파일 이름은 표준 이름으로 고정됩니다.
- 배포 전에는 실행 파일 버전, 문서에 적힌 버전과 검수 결과, 변경 이력, ZIP 안의 안내서와 그림을 확인합니다. 서명이나 재빌드 등으로 실행 파일이 바뀌면 재검수하고 새 해시를 기록합니다.
- Git에는 소스와 문서를 반영합니다. 검수한 커밋에 버전 태그를 연결하고 ZIP 및 확인값 파일을 같은 GitHub Release에 첨부합니다. 공개 후 자산 이름, 용량, SHA-256 및 링크를 확인합니다.
