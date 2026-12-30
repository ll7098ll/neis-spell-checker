# 한글 자동화용 보안 모듈

HWPX의 로컬 검사와 사본 저장에는 별도 모듈이 필요하지 않습니다. 한글 자동화를 사용할 때는 PC의 보안 설정에 따라 문서 접근 확인 창이 나타날 수 있습니다. 열려는 파일과 경로를 확인한 뒤 학교의 보안 기준에 따라 처리하세요.

[v0.5.3 공개 배포본](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3)에는 `FilePathCheckerModule.dll`이 포함돼 있지 않습니다. 한글 검사를 사용할 수 없으면 HWPX로 저장한 파일을 로컬 모드에서 검토할 수 있습니다. HWP 자체를 읽으려면 한글 COM 변환이 필요합니다.

## 직접 빌드하는 경우

기관에서 배포를 허용한 공식 모듈이 있으면 빌드 전에 `assets/FilePathCheckerModule.dll`에 둡니다. `build_exe.ps1`은 파일이 있을 때만 포함합니다. 자동화 시 프로그램이 모듈을 찾으면 현재 사용자 계정의 한글 모듈 경로에 등록할 수 있습니다.

공개 ZIP을 만드는 `tools/package_release.py`는 이 DLL이 실행 파일 안에 있으면 중단합니다. 공개 배포용 실행 파일은 모듈이 없는 소스 폴더에서 별도로 빌드하세요. [Windows 배포와 검증](../docs/RELEASING.md)에서 절차를 확인할 수 있습니다.
