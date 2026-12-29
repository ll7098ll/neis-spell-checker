# 시스템 아키텍처 · 보안 · 빌드 가이드

## 1. 전체 파이프라인 구조

```mermaid
flowchart TD
    A[".hwpx / .hwp 입력"] --> B["hwpx_parser.py + neis_filter.py<br/>표 rowSpan/colSpan 파싱 · 봉사/동아리명 마스킹"]
    B --> C["table_stitcher.py<br/>나이스 페이지 잘림 자동 연결 · 세그먼트 좌표 보존"]

    C --> D1["Tier 1 / Tier 2<br/>hwp_engine.py / nocom_engine.py<br/>한컴 F8 백그라운드 스캔"]
    C --> D2["korean_checker.py<br/>오프라인 Kiwi 조사 호응 · 빈발 오타 · 숨은 공백<br/>(한컴 PC 사용자 사전 독립)"]
    C --> D3["officer_checker.py<br/>임원기록 F8 보호 · 6대 기간 검증 · 교차 대조"]
    C --> D4["review_rules.py<br/>사전 0% 11대 구조·문맥 생기부 검토"]

    D1 --> E["spacing_filter.py + whitelist.py<br/>NFD 자모 분류 · 문서 반복어 합의 · 중복 제거"]
    D2 --> E
    D3 --> F["통합 검토 모델 (ScanResult)"]
    D4 --> F
    E --> F

    F --> G["gui.py / cli.py<br/>2단계 교사 선택 검토 + 임원 기간 대조표"]
    G --> H["hwpx_writer.py / hwp_engine.py<br/>네이티브 수정표시 + 기재요령 형광펜·메모 반영"]
    G --> I["reporter.py<br/>4시트 Excel 리포트 (수식 인젝션 방어)"]
```

---

## 2. 모듈 구성

| 모듈 | 역할 |
|---|---|
| `src/saenggibu_checker/models.py` | `SpellIssue`, `LocalRuleIssue`, `OfficerRecord`, `CellRecord`, `StitchedParagraph`, `ScanResult`, `CheckResult`, `CheckOptions`, `RuleSeverity` |
| `src/saenggibu_checker/neis_filter.py` | 봉사활동 전체 제외, 동아리명·학교스포츠클럽명 열/헤더/인라인 접두 마스킹(`orig_offset` 보존) |
| `src/saenggibu_checker/hwpx_parser.py` | 순수 `lxml` 기반 OWPML(`.hwpx`) 표 구조 파싱, `rowSpan`/`colSpan` 전파, 학생 성명·동아리명 자동 추출 |
| `src/saenggibu_checker/table_stitcher.py` | 페이지 넘김 잘림 셀 다중 페이지 연결 및 경계 오탈자(`풀│엇다`) 양측 세그먼트 좌표 매핑 |
| `src/saenggibu_checker/officer_checker.py` | 임원 명칭·기간 F8 오탐 보호 구간 산출 및 6대 임원기록 검증·반 전체 기간 교차 대조 |
| `src/saenggibu_checker/korean_checker.py` | `kiwipiepy` 오프라인 형태소 분석기 기반 받침 조사 호응 대조 검증, 한컴 사용자 사전 독립 오타 보완, 숨은 공백/중복 부호, 인용 보호 문장 분리기 |
| `src/saenggibu_checker/review_rules.py` | 사전 0% 구조·문맥 생기부 11대 검토 엔진 (HWPX 원문 문단·문자 좌표 매핑 포함) |
| `src/saenggibu_checker/spacing_filter.py` | NFD 자모 편집거리 기반 오탈자/문체/띄어쓰기 분류, 연속 공백 전수 검사, 문서 반복 미등재어 합의 |
| `src/saenggibu_checker/whitelist.py` | 호환 자모 조합, 학생 성명/동적 동아리명/허용 단위 매칭 (다어절 실제 변경 토큰 정밀 대조) |
| `src/saenggibu_checker/hwp_engine.py` | Tier 1 한컴 COM 고속 멀티워커 백그라운드 엔진 (2014~2024 호환) |
| `src/saenggibu_checker/nocom_engine.py` | Tier 2 No-COM 직접 `Hwp.exe` + F8 UIA 호환 엔진 (한글 2024 Edu 등) |
| `src/saenggibu_checker/hwp_compat.py` | Win32/MFC(2014/NEO) 및 WPF(2018~2024) 공용 스텔스 윈도우·UIA 어댑터 |
| `src/saenggibu_checker/hwpx_writer.py` | 순수 OWPML(KS X 6101) XML 라이터 — 네이티브 `deleteBegin`/`insertBegin` 수정표시 및 색상별 `markpenBegin`+`MEMO` 기록 |
| `src/saenggibu_checker/pipeline.py` | 3-Tier 엔진 자동 선택, Stage 1(스캔) / Stage 2(선택 적용) 오케스트레이션, 원본 SHA-256 검증, `%TEMP%` 자동 정리 |
| `src/saenggibu_checker/security.py` | 한컴 다중 버전 설치/COM 탐지, 보안 모듈 등록, `%APPDATA%\HNC\User` 사용자 사전 읽기 전용 진단, PID 격리 정리 |
| `src/saenggibu_checker/reporter.py` | 4시트 스타일 엑셀(`.xlsx`) 생성기 (XML 제어문자 제거 + 엑셀 수식 인젝션 방어) |
| `src/saenggibu_checker/gui.py` | PySide6 3단계 데스크톱 GUI (규칙 체크박스 + 임원 기간 대조표 + 폴더/ZIP 일괄 받기) |
| `src/saenggibu_checker/cli.py` | `saenggibu-checker doctor` / `check` CLI |

---

## 3. 보안 · 개인정보 보호 불변식

1. **100% 오프라인 보장**: 외부 API/LLM/HTTP 호출 코드가 전혀 없으며, 모든 pytest 스위트(`test_unit_offline.py`, `test_e2e_nocom.py`, `test_e2e_hancom.py`)는 `socket.socket`을 강제 차단한 상태에서 실행됩니다.
2. **원본 파일 불변(Immutable Source)**: 분석과 수정은 항상 사본에서만 수행하며, 적용 전후 원본 파일의 SHA-256 해시 일치를 검증합니다.
3. **임시 파일·프로세스 자동 정리**: `%TEMP%\saenggibu_scan_*` 임시 사본은 정상 종료·예외·중단·재실행 시 즉시 삭제되며, 이 도구가 직접 실행한 `Hwp.exe` PID만 격리 추적해 정리합니다(교사가 원래 열어둔 한글 창은 절대 건드리지 않음).
4. **한컴 개인 설정 비파괴**: PC의 `%APPDATA%\HNC\User\...` 개인 사용자 사전은 읽기 전용 진단만 수행하며 절대 수정·삭제하지 않습니다.

---

## 4. 개발 · 테스트 · 단일 `.exe` 빌드

```powershell
# 1. 개발 환경 동기화
uv sync

# 2. 전체 테스트 (오프라인 20건 + 설치된 한컴 E2E 자동 실행)
uv run pytest -v -p no:faulthandler

# 3. 단일 포터블 .exe 빌드 (kiwipiepy 오프라인 모델 + uiautomation 포함)
powershell -ExecutionPolicy Bypass -File build_exe.ps1
```

- 빌드 결과물: `dist_onefile\학교생활기록부_오탈자_점검기.exe` 및 루트 `학교생활기록부_오탈자_점검기.exe`
- `.gitignore` 정책상 대용량 바이너리(`.exe`, `.zip`, `.dll`) 및 테스트용 개인정보 문서(`.hwpx`, `.hwp`, `.xlsx`)는 Git 저장소에 커밋하지 않고, 빌드된 `.exe`는 **GitHub Releases**에 첨부하여 배포합니다.
