<div align="center">

![학교생활기록부 점검기 · NEIS Spell & Policy Checker Banner](./docs/assets/banner.svg)

# 학교생활기록부 점검기 · NEIS Spell & Policy Checker

**Windows에서 종합일람표(HWPX · HWP · XLSX · PDF)를 100% 오프라인으로 점검하고, 학생 원문과 교정 이유를 검토해 선택한 항목만 한글 수정표시 사본과 Excel 보고서로 만드는 데스크톱 앱**  
*Offline Windows NEIS School Record Spell, Spacing & Compliance Checker with Track-Changes HWPX Export (PySide6 · kiwipiepy · Hancom)*

[![Python](https://img.shields.io/badge/Python-3.12_·_PySide6_Qt-006D65?style=flat-square&logo=python&logoColor=white)](./pyproject.toml)
[![Release](https://img.shields.io/badge/Release-v0.5.3_UI2-0D9488?style=flat-square)](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3)
[![Offline](https://img.shields.io/badge/Privacy-100%25_PC_오프라인_처리-0284C7?style=flat-square)](./docs/PRIVACY.md)
[![Formats](https://img.shields.io/badge/Input-HWPX_·_HWP_·_XLSX_·_PDF-D97706?style=flat-square)](#-지원-형식-및-작업-범위)
[![CI](https://img.shields.io/badge/Build_Check-GitHub_Actions-1E293B?style=flat-square&logo=githubactions&logoColor=white)](https://github.com/ll7098ll/neis-spell-checker/actions/workflows/build.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-059669?style=flat-square)](./LICENSE)

[⬇️ Windows v0.5.3 UI2 받기](https://github.com/ll7098ll/neis-spell-checker/releases/download/v0.5.3/neis-spell-checker-v0.5.3-UI2-win-x64.zip) · [🔐 릴리스·검증값](https://github.com/ll7098ll/neis-spell-checker/releases/tag/v0.5.3) · [✨ 핵심 기능](#-핵심-기능) · [🔄 아키텍처](#-아키텍처-및-워크플로) · [🖼️ 화면 미리보기](#-화면-미리보기) · [📖 교사용 설명서](./docs/USER_GUIDE.md) · [💬 문의 및 오류 제보](#-문의-및-오류-제보)

</div>

> **[Code signing policy (`CODE_SIGNING.md`)](./CODE_SIGNING.md)** · 현재 배포본 `v0.5.3`에는 전자서명이 없습니다. Windows 스마트 앱 컨트롤이 실행을 차단하면 보안 설정을 유지하고 [문의 및 오류 제보](#-문의-및-오류-제보)해 주세요. `v0.5.4`는 개발 중입니다.  
> This project is applying to [SignPath Foundation](https://signpath.org/) for free code signing. No release has been signed by the Foundation yet.

---

## ✨ 핵심 기능

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="./docs/assets/icons/f1.svg" width="32" align="left" hspace="10" alt="다중 일람표 입력과 100% 오프라인 점검" />
      <strong>다중 일람표 입력 &amp; 100% PC 오프라인 점검</strong><br/><br/>
      HWPX·HWP·XLSX·XLSM·텍스트 PDF 종합일람표를 읽어 맞춤법, 기재 표현, 학생 간 동일 문장, 임원 기간과 누락 후보를 점검합니다. 모든 입력 자료는 외부 전송 없이 현재 PC 안에서만 처리합니다.
    </td>
    <td width="50%" valign="top">
      <img src="./docs/assets/icons/f2.svg" width="32" align="left" hspace="10" alt="격리 데스크톱 백그라운드 한글 병렬 검사" />
      <strong>격리 데스크톱 백그라운드 한글 검사 &amp; 먼저 보기</strong><br/><br/>
      한컴오피스 한글 맞춤법 검사를 현재 화면과 분리된 Windows 데스크톱에서 병렬 실행해 작업 화면을 빼앗지 않습니다. 로컬 점검이 끝나면 <strong>먼저 보기</strong>로 즉시 검토를 시작할 수 있으며, <code>변경 구간 재점검</code>과 경계 문단 대조를 지원합니다.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="./docs/assets/icons/f3.svg" width="32" align="left" hspace="10" alt="UI2 전체 검토와 학생별 원문 연동 검토" />
      <strong>UI2 전체 검토 ↔ 학생별 원문 연동 검토</strong><br/><br/>
      학생 원문 발췌와 교정안, 확인 이유를 한눈에 비교합니다. 빨강 <strong>우선 확인</strong> · 주황 <strong>확인 권장</strong> · 파랑 <strong>참고</strong>로 우선순위를 구분하고, <strong>확인 완료</strong>와 <strong>사본 반영</strong>, 항목별 교정어 초안을 독립적으로 관리합니다.
    </td>
    <td width="50%" valign="top">
      <img src="./docs/assets/icons/f4.svg" width="32" align="left" hspace="10" alt="재검증 한글 수정표시 사본과 Excel 보고서" />
      <strong>원본 보존 · 한글 수정표시 HWPX 사본 &amp; Excel 보고서</strong><br/><br/>
      저장 전 예상 수정표시·메모·보류 건수와 화면 밖 선택을 미리 확인한 뒤, 선택한 항목만 새 HWPX 사본에 수정표시·형광펜·메모로 기록하고 XML을 다시 읽어 무결성을 검증합니다. 통합 Excel 보고서와 인쇄도 함께 지원합니다.
    </td>
  </tr>
</table>

---

## 🔄 아키텍처 및 워크플로

<div align="center">

![학교생활기록부 점검기 Architecture & Workflow](./docs/assets/architecture.svg)

</div>

<details>
<summary><b>📊 파일 분석·검토·사본 생성 상세 파이프라인 펼치기 (Mermaid)</b></summary>

```mermaid
flowchart TD
    A["HWPX 사본 또는 HWP의 COM 변환본"] --> C["hwpx_parser"]
    B["XLSX·XLSM 일람표 또는 PDF 텍스트"] --> D["read_only_inputs"]
    C --> E["CellRecord"]
    D --> E
    E --> F["table_stitcher · 검사 문단과 원문 위치"]
    E --> G["record_checks · 출결과 봉사 실적"]
    F --> H["맞춤법 검사와 기재요령 점검"]
    G --> I["ScanResult"]
    H --> I
    I --> O["전체 검토 · 학생별 검토"]
    O --> J["검토 목록 Excel 내보내기 · 인쇄"]
    O -->|문서 반영 가능| P["저장 전 확인 · 예상 건수"]
    P -->|사본 만들기| K["apply_plan · 원문과 선택 항목 대조"]
    K --> L["hwpx_writer · XML 작성과 재검증"]
    L --> M["새 HWPX 확정"]
    M -->|보고서 생성 설정| N["결과 Excel 보고서"]
```

</details>

---

## 🖼️ 화면 미리보기

![가상 학급의 전체 검토 화면. 선택한 지적의 앞뒤 원문, 교정안과 확인 이유를 함께 보여 줍니다.](./docs/images/review.png)

| 파일과 기준 | 학생별 검토 | 작은 창에서 검토 |
| :---: | :---: | :---: |
| ![파일과 기준 화면](./docs/images/start.png) | ![학생별 검토 화면](./docs/images/student.png) | ![작은 창 검토 화면](./docs/images/compact.png) |

> 위 화면 예시는 모두 가상 학급 자료로 작성되었습니다. · [문의 창 예시](./docs/images/contact.png)

---

## ⬇️ 다운로드 및 빠른 시작

배포 ZIP([**Windows 64비트용 v0.5.3 UI2 다운로드**](https://github.com/ll7098ll/neis-spell-checker/releases/download/v0.5.3/neis-spell-checker-v0.5.3-UI2-win-x64.zip))을 새 폴더에 **모두 압축 풀기**로 푼 뒤 **`학교생활기록부_점검기`** 실행 파일을 엽니다. 함께 제공하는 **`처음_사용하기.html`**은 인터넷 없이 열립니다.

* 실행 파일에는 Python이 내장되어 있습니다. 한글 맞춤법 연동과 HWP 변환에는 PC에 설치된 **한컴오피스 한글**이 필요합니다.
* 한글 환경을 확인할 때 별도로 설치한 [한글 자동화 모듈](./assets/README.md)의 경로가 현재 사용자 레지스트리에 등록될 수 있으며, 공개 ZIP에는 이 모듈이 포함되지 않습니다.

### 4단계 사용 흐름

1. **파일과 기준** — 파일이나 폴더를 넣고 학교급·학년도·작성 시점을 확인한 뒤 **분석 시작**을 누릅니다. 기본값은 초등학교·2026학년도·작성 중이며, 띄어쓰기·한글 표시 방식·저장 폴더는 **검사·저장 옵션 펼치기**에서 조정합니다.
2. **검토** — **검사 범위 보기**로 파일별 판독 결과와 경고를 확인합니다. **전체 검토**에서 원문·교정안·이유를 함께 읽고, 학생 이름을 눌러 같은 항목을 **학생별 검토**에서 엽니다.
3. **사본 반영** — 반영할 항목을 고른 뒤 **저장 전 확인**에서 화면 밖 선택과 미저장 교정어, 예상 수정표시·메모·보류 수를 확인하고 **사본 만들기**로 원본과 별도의 HWPX를 생성합니다. 엑셀·PDF 출력은 **검토 목록 저장 · 인쇄**를 사용합니다.
4. **결과** — **한글 사본 열기**로 사본을 열고, 한글 2024의 **검토 → 최종본 및 변경 내용**에서 취소선과 밑줄을 확인해 **적용** 또는 **적용 안 함**을 선택합니다. 메모는 별도로 확인하고, 확정한 내용만 나이스에 직접 반영합니다.

### 지원 형식 및 작업 범위

| 입력 형식 | 가능한 작업 |
| :--- | :--- |
| **HWPX** | 학생·영역별 검토와 수정표시 사본, Excel 보고서. 기존 수정표시가 있거나 판독 가능한 서술 문단이 없으면 검토 전용 |
| **HWP** | 한글 COM을 이용해 작업용 HWPX로 변환 후 점검 |
| **XLSX · XLSM** | 일람표의 저장값으로 검토하고 Excel로 내보내기. 수식·매크로 실행 안 함 |
| **PDF** | 학급과 열을 확인한 단순 표는 학생별로 검토. 나머지는 쪽별 텍스트로 검토. 이미지 OCR 미지원 |

---

## 🔍 핵심 점검 엔진 및 UI2 검토 기능

### 1. 백그라운드 격리 검사 · 병렬 처리 · 재점검

* **먼저 보기 & 병렬 검사** — 한글 연동을 켜고 HWPX 한 개를 분석하면 로컬 점검과 한글 준비가 동시에 시작됩니다. **로컬 점검 완료** 후 **먼저 보기**를 누르면 한글 검사를 계속하면서 원문과 지적을 읽을 수 있고, **한글 중단 · 현재 결과로 검토**로 로컬 결과만 즉시 검토할 수 있습니다. (Excel·PDF는 로컬 검사만 사용)
* **분리된 Windows 데스크톱** — 한글 맞춤법 검사는 현재 화면과 분리된 Windows 데스크톱에서 실행해 작업 포커스를 방해하지 않습니다. 분리할 수 없는 환경에서는 HWPX 로컬 결과와 경고를 표시하며, 구형 HWP 변환 시에는 파일 접근 승인이 필요할 수 있습니다.
* **문단 구간 분할 & 경계 대조** — 큰 문서는 문단별 어절 수·경계 문단·앞 문맥(띄어쓰기 일관성)을 합산해 여러 구간으로 나눠 병렬 검사합니다. 경계 두 문단을 양쪽에서 대조하고, 확인되지 않은 구간은 재검사하며 경계 불일치 시 원래 순서로 전수 재검사합니다.
* **변경 구간 재점검 vs 전체 재점검** — 단일 HWPX 검토 중 **변경 구간 재점검**을 고르면 입력과 문맥이 그대로인 구간의 한글 결과를 이어 쓰고 로컬 규칙만 전체 재적용합니다. 한글 설정이나 개인 사전을 바꿨다면 **전체 재점검**을 선택하세요.

### 2. UI2 원문 연동 검토 · 교정어 초안

* **전체 검토 ↔ 학생별 검토** — **전체 검토**에서 원문을 클릭하거나 `↑`·`↓` 키로 이동하면 오른쪽(좁은 창에서는 하단)에 학생 원문·교정안·확인 이유가 동기화됩니다. 원문의 다른 강조 부분을 클릭하면 목록도 해당 항목으로 이동하며, 학생 이름 클릭이나 `Enter`로 **학생별 검토**로 전환합니다.
* **우선순위 & 단축키** — 빨강 **우선 확인**, 주황 **확인 권장**, 파랑 **참고**로 검토 순서를 구분합니다. **미확인**과 **우선 확인**을 함께 켜면 아직 읽지 않은 오탈자·명백한 띄어쓰기·필수 기재요령 항목만 집중 검토할 수 있습니다. `Ctrl+Enter`(**확인 후 다음**)는 읽음 처리, `F6`(**건너뛰기**)는 상태 유지 이동이며, 둘 다 사본 반영 여부는 바꾸지 않습니다.
* **교정어 초안 & 화면 밖 선택** — 입력칸에서 교정어를 고르거나 직접 쓴 뒤 **교정어 저장**(`Enter`)을 누르면 **사본 반영**이 선택되고, 비워서 **메모로 저장**하면 원문을 유지합니다(`Esc` 취소). 미저장 교정어는 세션 내 항목별로 임시 유지되지만 **저장하지 않으면 사본에 반영되지 않습니다.** 필터로 가려진 선택은 하단 **화면 밖 선택 → 선택 보기**에서 전체 확인할 수 있으며, **비교 · 통계 · 임원**에서 맞춤법 일괄 선택 및 되돌리기를 지원합니다.

### 3. 기본 검사 기준 · 세부 규칙 · 주의사항

* **보수적 기본 선택** — 로컬 규칙으로 확인되지 않은 한글의 단어 변경 제안은 기본 선택에서 제외하며, 문맥 판단이 필요한 **표기 확인**은 일괄 선택에서도 제외합니다. 수업 설명 문장의 ‘나의’/‘내’ 오탐을 줄이고, 짧은 문장과 4명 이상 중복 및 선택적 유사 비교를 지원합니다.
* **세부 규칙 & 학교 기준** — **점검 규칙 설정 → 세부 규칙·사전**에서 68개 세부 기준을 검색·제외하고, **학교 기준·교정어**에서 허용 기관명·학년말 수업일수 하한·학교 교정어를 지정합니다. 민감 기재·붙여넣기 흔적 검사는 기본 비활성화(켜도 검토 안내 전용)이며, 앱 사용 중 `F1`으로 언제든 안내를 열 수 있습니다.
* **검토 시 주의** — 같은 문장 사용만으로 오기재를 단정하지 말고 학생별 원문을 확인하세요. **확인 완료**와 **사본 반영**은 독립 관리되며, 위치가 불확실한 지적은 검토 전용으로 남습니다. 보고서와 수정표시 사본에도 학생 개인정보가 남을 수 있으므로 저장 위치와 전달 대상을 꼭 확인하세요.

> **💡 ‘(소수)÷(소수)’가 사본에 없을 때** — 전체 검토에서 **우선 확인** 필터를 끄고 `÷`를 검색하세요. 나눗셈 기호는 **확인 권장 · 특수문자 지양**으로 표시되며, 기재요령 표시가 켜진 상태에서 **사본 반영**을 선택하면 기호에 형광펜과 메모가 기록됩니다. ([검사 설정과 반영 조건](./docs/USER_GUIDE.md#문제-해결과-자주-묻는-질문))

---

## 🚀 소스에서 실행 · 테스트 · 실행 파일 빌드

Windows 환경에서 Python 3.12 이상과 `uv`를 준비한 뒤 프로젝트 루트에서 실행합니다.

```powershell
uv sync --locked --group dev
uv run saenggibu-gui
uv run saenggibu-checker doctor
uv run saenggibu-checker check --local-only --school-level elementary --school-year 2026 --check-attendance .\sample.hwpx
```

> CLI는 기본 선택 항목을 바로 적용합니다. 수동 선택 검토는 GUI를 사용하세요. 옵션 안내: `uv run saenggibu-checker check --help`

### 자동 테스트 및 Windows 단일 EXE 빌드

```powershell
# 회귀 테스트 (실제 한글 연동 제외)
uv run --locked python -m pytest -q tests --ignore=tests/test_e2e_hancom.py --ignore=tests/test_e2e_nocom.py

# 한글 연동 통합 테스트 (열린 사용자 문서가 없는 전용 환경에서 실행)
uv run pytest -q tests/test_e2e_hancom.py tests/test_e2e_nocom.py

# 공개용 Windows 단일 실행 파일 빌드 · 검증 · 릴리스 패키징
.\build_exe.ps1 -PublicBuild
.\tools\verify_windows_build.ps1
uv run --locked python tools/package_release.py --output build/package-check
```

* 빌드 결과는 `dist_onefile`에 저장되며 동일 이름이 있으면 `-ReleaseName`으로 새 이름을 지정합니다. 배포본에는 기본 사전 2종만 포함하고 개인 설정 파일은 제외합니다.
* 배포 ZIP 재생성 및 SHA-256 검증은 [배포 절차](./docs/RELEASING.md)를 참조하세요. [Windows 빌드 검사 워크플로](https://github.com/ll7098ll/neis-spell-checker/actions/workflows/build.yml)는 서명과 자동 배포를 수행하지 않습니다.

---

## 📁 프로젝트 구조

```text
neis-spell-checker/
├─ src/saenggibu_checker/            # Python 3.12 · PySide6 핵심 애플리케이션 패키지
│  ├─ pipeline.py · models.py        # 분석(ScanResult)과 저장(CheckResult) 분리 파이프라인
│  ├─ hwpx_parser.py · table_stitcher.py · source_map.py # HWPX 표 파싱·페이지 연결·좌표 복원
│  ├─ read_only_inputs.py · pdf_grid.py # XLSX·XLSM·텍스트 PDF 읽기 전용 파서
│  ├─ hwp_engine.py · nocom_engine.py · isolated_hancom.py · desktop_worker.py # 격리 한글 COM/No-COM 병렬 엔진
│  ├─ scan_partition.py · f8_snapshot.py · scan_wire.py # 구간 분할·경계 검증·변경 구간 재점검
│  ├─ korean_checker.py · spacing_filter.py · spelling_pairs.py · whitelist.py # kiwipiepy 로컬 문법·띄어쓰기·화이트리스트
│  ├─ review_rules.py · rule_catalog.py · officer_checker.py · class_checks.py · record_checks.py # 기재요령·임원·중복·출결/봉사
│  ├─ apply_plan.py · hwpx_writer.py · reporter.py # 원문 대조·수정표시/메모 HWPX 작성·재검증·Excel 보고서
│  └─ gui.py · class_review.py · review_panel.py · save_preview.py · contact.py # UI2 검토 화면·저장 미리보기·문의 창
├─ config/                           # 기본 예외어·금지어 사전 (whitelist_default.txt · forbidden_words_default.txt)
├─ assets/                           # 앱 아이콘(checker.ico) 및 한컴 보안 모듈 안내(README.md)
├─ docs/                             # 교사용 설명서·기재요령·아키텍처·검수·개인정보·배포 문서, 스크린샷, 배너 SVG
├─ tests/                            # 단위·UI·XML 재검증·한글 COM/No-COM 통합 테스트 스위트
├─ tools/                            # 릴리스 패키저(package_release.py), 빌드 검증(verify_windows_build.ps1), 버전·라이선스
├─ app_entry.py · build_exe.ps1      # PyInstaller 단일 EXE 진입점 및 빌드 스크립트
├─ 처음_사용하기.html                # 오프라인 교사용 빠른 시작 안내 페이지
└─ pyproject.toml · CHANGELOG.md · CODE_SIGNING.md · LICENSE
```

---

## 📚 문서 안내 및 문의

### 관련 문서 허브

| 문서 | 내용 |
| :--- | :--- |
| [교사용 설명서 (`docs/USER_GUIDE.md`)](./docs/USER_GUIDE.md) | 4단계 사용법, 필터·단축키, 문제 해결과 자주 묻는 질문 |
| [검사 규칙과 근거 (`docs/NEIS_RULES_GUIDE.md`)](./docs/NEIS_RULES_GUIDE.md) | 초·중·고 기재요령 68개 세부 규칙, 임원·중복·출결 기준 |
| [개발 구조 (`docs/ARCHITECTURE.md`)](./docs/ARCHITECTURE.md) | 파싱·좌표 복원, 격리 한글 병렬 처리, HWPX XML 작성·재검증 설계 |
| [검수 기록 (`docs/VERIFICATION.md`)](./docs/VERIFICATION.md) | 한글 2024 가상 일람표 수정 수락·거부 검수 범위와 한계 |
| [개인정보와 오류 제보 (`docs/PRIVACY.md`)](./docs/PRIVACY.md) | 오프라인 데이터 처리 원칙 및 가상 예시 기반 오류 제보 방법 |
| [코드 서명 정책 (`CODE_SIGNING.md`)](./CODE_SIGNING.md) · [배포 절차 (`docs/RELEASING.md`)](./docs/RELEASING.md) | 미서명 배포본 안내, SignPath 신청 준비, 패키지 무결성 검증 |
| [변경 이력 (`CHANGELOG.md`)](./CHANGELOG.md) · [배포 구성 요소 (`docs/THIRD_PARTY.md`)](./docs/THIRD_PARTY.md) | 버전별 변경 사항 및 외부 라이브러리·모델 라이선스 고지 |

### 문의 및 오류 제보

앱 상단 **문의** 또는 **사용 안내(`F1`) → 문의**에서 [문의 창](./docs/images/contact.png)을 열어 주소를 복사하거나 원하는 채널을 선택할 수 있습니다.

* **이메일** : [ll7098ll@bonggokcho.com](mailto:ll7098ll@bonggokcho.com)
* **GitHub** : [개발자 ll7098ll](https://github.com/ll7098ll) · [점검기 공개 문의 및 개선 제안](https://github.com/ll7098ll/neis-spell-checker/issues)

> ⚠️ GitHub 이슈는 공개됩니다. 이메일과 이슈 모두 **학생 이름, 실제 기록, 보고서, 파일 경로를 빼고** [가상 예시와 재현 순서](./docs/PRIVACY.md#오류-제보-예시)를 알려 주세요. 앱에서 문의 창을 열거나 주소를 복사해도 검사 자료는 전송되지 않습니다.

---

## 📄 라이선스 (License)

이 프로젝트에서 작성한 소스는 [MIT License](./LICENSE)로 제공합니다. 수정하거나 재배포할 때 저작권 표시와 허가문을 포함하세요. 외부 라이브러리와 모델에는 [각 구성 요소의 라이선스](./docs/THIRD_PARTY.md)가 적용됩니다.
