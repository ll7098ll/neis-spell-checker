# Hancom Security Module (`FilePathCheckerModule.dll`)

한컴오피스 한글 자동화(COM) 실행 시 매 파일마다 뜨는 보안 접근 허용 팝업을 생략하기 위해 한컴 공식 보안 모듈(`FilePathCheckerModule.dll`)을 사용합니다.

- **일반 사용자(교사)**: GitHub **Releases**에서 배포되는 `학교생활기록부_오탈자_점검기.exe`를 내려받아 바로 실행하시면 됩니다.
- **소스에서 직접 실행·빌드하는 개발자**: 한컴 개발자 포털 등에서 공식 `FilePathCheckerModule.dll`을 받아 이 폴더(`assets/FilePathCheckerModule.dll`)에 위치시킨 뒤 실행하거나 `build_exe.ps1`로 빌드하세요. (없어도 동작하며, 최초 파일 열기 시 한글 보안 창에서 `[모두 허용]`을 클릭하면 됩니다.)
