# Code signing policy

**현재 서명 상태**　공개된 [v0.5.3 UI2](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3)의 Windows 실행 파일은 미서명입니다. SignPath Foundation에 아직 신청하지 않았습니다. 파일 확인값(SHA-256)으로 받은 파일이 배포본과 같은지 비교할 수 있습니다. 게시자 서명은 별도로 확인해야 합니다.

**Status**　The Windows executable in v0.5.3 is unsigned. The project is preparing an application to SignPath Foundation. No application or signing request has been submitted. The following policy governs future signed releases.

## Scope and responsibilities

The signing scope is the Windows x64 executable for **학교생활기록부 점검기** built from [ll7098ll/neis-spell-checker](https://github.com/ll7098ll/neis-spell-checker). It includes open-source dependencies packaged with PyInstaller. We will not submit third-party libraries for separate signing, local builds, or binaries supplied by others. The public package excludes Hancom Office and its optional file-access DLL.

| Role | Responsible maintainer | Responsibility |
| --- | --- | --- |
| Author and committer | [@ll7098ll](https://github.com/ll7098ll) | Maintain the source, locked dependencies and build scripts. |
| Reviewer | [@ll7098ll](https://github.com/ll7098ll) | Review external contributions, including changes to workflows, before merging. |
| Signing approver | [@ll7098ll](https://github.com/ll7098ll) | Inspect the commit, build results and artifact for each release and manually approve or reject its signing request. |

All project team members must use multi-factor authentication for GitHub and SignPath access.

## Release controls

1. Build from a reviewed commit on GitHub-hosted Windows runners. Run the automated tests and the executable's GUI self-test. Record the commit, build run and artifact identity.
2. Inspect the executable before any signing request. Check its product name and version against the release, compare both bundled dictionaries with the source, and reject unexpected settings, student documents, logs or `FilePathCheckerModule.dll`. Use synthetic data for checks.
3. After project acceptance, restrict signing to approved release builds using [SignPath's GitHub integration](https://docs.signpath.io/trusted-build-systems/github) and product metadata restrictions. Require manual approval for each release. Only the designated release workflow may request signing.
4. Verify the returned executable's Authenticode signature, expected publisher and timestamp. Inspect it again, test the program and package that same file without rebuilding. Verify the ZIP contents, record SHA-256 checksums for the ZIP and EXE, and test the distributed copy with Windows Smart App Control enabled. Withhold the signed release if any check fails.
5. Link this policy from the project home page and release notes. Use the following [required attribution](https://signpath.org/terms) only after the Foundation signs a release.

> Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).

## Privacy and verification

The checker processes school records on the user's PC. Optional Hancom integration passes documents or text to the installed word processor. The checker does not upload records or reports to the maintainer, GitHub or a signing service. Contact links open the user's browser or mail client only on request. See the [privacy policy](docs/PRIVACY.md) for local storage, optional module registration and support channels.

Compare the downloaded ZIP and extracted EXE with the checksums on the corresponding [GitHub release](https://github.com/ll7098ll/neis-spell-checker/releases). For a release identified as signed, check the publisher and signature status in Windows file properties. If checks fail, stop and [report the issue](https://github.com/ll7098ll/neis-spell-checker/issues) with the release version and checksum only. Do not include school records or personal details.
