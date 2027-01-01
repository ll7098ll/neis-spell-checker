# SignPath Foundation application draft

**공개 프로젝트에 관한 신청 자료입니다.** 아래 내용은 [재단 신청 양식](https://signpath.org/apply)에 활용할 수 있는 초안입니다. 신청자 개인정보와 접수 내역은 이 문서에 기록하지 않습니다. 서명 여부는 [Code signing policy](../CODE_SIGNING.md)에서 확인하세요.

## Project information

| Field | Proposed answer |
| --- | --- |
| Project | 학교생활기록부 점검기 (Korean School Record Checker) |
| Tagline | An offline Windows tool that helps teachers in South Korea review school records. |
| Category | Educational |
| Maintainer type | Individual maintainer(s) |
| Build system | GitHub Actions |
| Maintainer and proposed signing approver | [ll7098ll](https://github.com/ll7098ll) |
| Source and project home | https://github.com/ll7098ll/neis-spell-checker |
| Distribution | [GitHub Releases](https://github.com/ll7098ll/neis-spell-checker/releases) · [v0.5.3 sample release](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3) |
| License for project code | [MIT](../LICENSE) · [Third-party notices](THIRD_PARTY.md) |
| Target | Windows x64, portable PyInstaller executable packaged in a ZIP with documentation and license notices |
| Policies | [Code signing policy](../CODE_SIGNING.md) · [Privacy policy](PRIVACY.md) |
| Build verification | [Windows build workflow](../.github/workflows/build.yml) · [Source commit](https://github.com/ll7098ll/neis-spell-checker/commit/7ef2f73dff8bc8e0a82b291519f7ba89ebafaa71) · [GitHub-hosted Windows run](https://github.com/ll7098ll/neis-spell-checker/actions/runs/53081719290) |

## What does the project do?

I maintain a free Windows desktop application that helps teachers in South Korea review school records before finalizing them. Teachers select local HWPX, HWP, Excel or text-based PDF files. The checker flags potential spelling errors, repeated sentences across students, missing entries and wording that needs review. Teachers decide what to accept. The application can mark selected changes in a separate HWPX copy and export review reports. It does not sign in to the NEIS school information system or submit changes to it.

The application processes records locally. HWP conversion and optional spelling checks use a separately installed copy of Hancom Office Hangul through Windows COM or UI automation. The public release excludes Hancom software and its optional file-access DLL. Teachers can review HWPX files without Hancom using the local-only mode. The application does not send student documents, reports or usage telemetry to the project.

## Why are you requesting code signing?

Windows Smart App Control blocked an unsigned v0.5.1 executable because it could not verify the publisher. I want teachers to be able to verify the origin and integrity of the program while keeping Windows protections enabled. I am requesting the Foundation's free signing service for this project's Windows executable only. I will not submit third-party binaries for separate signing.

## How will releases be built, reviewed and distributed?

The project uses Python 3.12, a committed `uv.lock` and PyInstaller. The proposed signing process starts from a reviewed commit on GitHub-hosted Windows runners. It includes automated tests, a GUI self-test and inspection of the bundled files and product metadata. The v0.5.3 release executable is 170,377,904 bytes (about 162.5 MiB). Please confirm that an executable of this size is supported.

As maintainer, I review external changes and will manually approve each signing request after checking the commit, workflow and artifact. After approval, I plan to verify the returned signature and timestamp, test the signed executable, and package that exact file for GitHub Releases with SHA-256 checksums. I will test the download on Windows 11 with Smart App Control enabled using synthetic school records.

## Public release history and evidence

The [GitHub Releases API](https://api.github.com/repos/ll7098ll/neis-spell-checker/releases) showed six releases as of 2027-01-01. The first was published on 2026-12-29 UTC. GitHub recorded 17 downloads of executable or ZIP assets across these releases, excluding separate checksum files. Counts can include repeat or maintainer downloads. They do not establish the number of teachers, schools or independent users.

| Release | Asset | GitHub download count |
| --- | --- | ---: |
| [v0.5.3](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3) | ZIP | 5 |
| [v0.5.2](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.2) | ZIP | 3 |
| [v0.5.1](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.1) | ZIP | 5 |
| [v0.2.1](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.2.1) | EXE | 1 |
| [v0.2.0](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.2.0) | EXE | 1 |
| [v0.1.0](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.1.0) | EXE | 2 |

Project documentation includes a [teacher guide](USER_GUIDE.md), a [review screenshot with fictional data](images/review.png), [release test records](VERIFICATION.md) and a [change history](../CHANGELOG.md). These are first-party materials. No independent endorsement is claimed.

## 제출 직전 확인할 항목

- [ ] [재단 조건](https://signpath.org/terms)과 현재 신청 양식을 확인합니다. 공개된 사용 후기나 외부 소개가 있다면 작성자와 학생의 개인정보가 없는 원문 링크만 추가합니다. 프로젝트의 짧은 운영 기간과 실제 사용 근거를 구분해 설명합니다.
- [ ] 공개 저장소에서 MIT 적용 범위와 각 의존성의 라이선스를 확인합니다. 기존 v0.5.3의 서명 상태와 새 버전의 준비 상태를 구분합니다.
- [ ] 저장소 첫 화면과 다운로드 페이지에서 **Code signing policy** 링크를 확인합니다. 양식에는 공개된 소스, 라이선스, 정책 문서의 GitHub URL을 사용합니다. 재단 서명 제공 표시는 승인 후 실제 서명된 릴리스에만 사용합니다.
- [ ] [빌드 절차](RELEASING.md)와 [GitHub Actions](https://github.com/ll7098ll/neis-spell-checker/actions)에서 같은 커밋의 성공 기록을 확인합니다. 검수한 커밋과 실행 기록의 고정 링크를 준비합니다. 로컬 실행 기록으로 GitHub 빌드 성공을 대신하지 않습니다.
- [ ] 저장소 권한, 코드 검토자와 서명 승인 담당자, GitHub 다중 인증 사용을 확인합니다. 승인 후에는 SignPath에서도 다중 인증을 사용합니다. 비밀번호, 토큰, 복구 코드나 인증 화면은 제출 자료에서 제외합니다.
- [ ] 실제 제출일 기준으로 릴리스 목록, 다운로드 수, 대상 버전 및 EXE 크기를 갱신합니다. 학생 기록, 원본 경고창 사진, 로컬 파일 경로, 학교 내부 자료는 첨부하지 않습니다.
