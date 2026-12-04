# 약제 급여기준 변경 이력 검색

건강보험 약제 급여기준(보건복지부 고시 「요양급여의 적용기준 및 방법에 관한 세부사항(약제)」)을 성분명이나 제품명으로 찾고, 시행일별로 무엇이 신설·변경·삭제되었는지 확인하는 검색 서비스입니다. 약제별 보험 인정기준과 허가사항 초과 사용 시 급여 기준, 약값 전액 본인부담 기준을 개정 이력과 함께 볼 수 있습니다. 식약처 허가 품목의 효능·효과(허가 적응증)와 그 변경 이력도 함께 조회됩니다.

**[검색 서비스 열기](https://rxcodelab.github.io/korea-drug-reimbursement-criteria/)**

> 검색 결과는 원문을 가공한 참고자료입니다. 실제 급여 적용이나 청구를 판단할 때는 최신 고시 원문을 확인하세요.

*English:* Search Korea's National Health Insurance drug reimbursement criteria (the Ministry of Health and Welfare notice on drug-specific coverage criteria, also referred to as HIRA drug reimbursement standards) by ingredient or brand name. Each criterion shows its full revision history with effective dates and notice numbers, alongside the MFDS (Ministry of Food and Drug Safety) approved indications of matching products and how those indications changed. Data is collected six days a week from official open APIs and is also published as a SQLite snapshot.

## 검색할 수 있는 내용

- 급여기준: 약제별 기준 본문, 신설·변경·삭제 이력, 시행일, 고시번호
- 관련 고시문과 첨부자료: 고시 개정문, 개정 이유, 변경 대비표, 질의응답
- 식약처 허가 품목: 효능·효과와 그 변경 이력. 건강보험 급여 여부와 관계없이 허가 품목 전체를 싣습니다.

## 검색 방법

검색창에 성분명(한글·영문), 제품명, 시행일, 고시번호를 입력합니다.

```text
다파글리플로진
dapagliflozin
포시가
2026-06-01
고시 제2026-117호
```

입력한 검색어를 그대로 포함한 항목을 찾습니다. 제목이나 성분명이 맞는 급여기준이 먼저 나오고 같은 기준의 개정은 최신 시행일부터 표시합니다.

## 약제별 페이지

급여기준마다 개정 전문을 시행일 순으로 모은 페이지가 있습니다. 성분명과 허가 품목, 함께 적용되는 일반원칙, 같은 분류의 다른 기준으로 이어지는 링크도 들어 있습니다.

- [Dapagliflozin 경구제 (다파글리플로진)](https://rxcodelab.github.io/korea-drug-reimbursement-criteria/criteria/396-dapagliflozin%EA%B2%BD%EA%B5%AC%EC%A0%9C.html)
- [Rivaroxaban 경구제 (리바록사반)](https://rxcodelab.github.io/korea-drug-reimbursement-criteria/criteria/333-rivaroxaban%EA%B2%BD%EA%B5%AC%EC%A0%9C.html)
- [당뇨병용제 일반원칙](https://rxcodelab.github.io/korea-drug-reimbursement-criteria/criteria/%EC%9D%BC%EB%B0%98%EC%9B%90%EC%B9%99-%EB%8B%B9%EB%87%A8%EB%B3%91%EC%9A%A9%EC%A0%9C.html)

전체 목록은 검색 페이지 아래 「수록된 약제 급여기준 목록」에 약효분류별로 정리되어 있습니다.

## 자료 출처와 갱신

- 급여기준: 법제처 국가법령정보센터 Open API
- 허가 품목: 공공데이터포털 식약처 의약품 제품 허가정보 API, 의약품안전나라 변경 이력

일요일을 제외한 매일 저녁 새 고시와 허가 변경을 확인하고 검증을 통과한 자료만 반영합니다. 갱신 중 문제가 발견되면 마지막으로 정상 확인된 자료를 유지합니다. 검색 페이지 아래에는 최근 고시 날짜와 마지막으로 수집에 성공한 날짜를 표시합니다. 상위 기관 수집이 실패한 날은 이 저장소에 `upstream-failure` 라벨을 붙인 issue로 기록합니다.

## 데이터 내려받기

검증을 통과한 자료는 [Releases](https://github.com/RxCodeLab/korea-drug-reimbursement-criteria/releases)에 SQLite 스냅샷(`criteria.db`)으로도 공개됩니다. 최신 파일은 [criteria.db](https://github.com/RxCodeLab/korea-drug-reimbursement-criteria/releases/latest/download/criteria.db)에서 바로 받을 수 있습니다.

`versions`·`attachments`·`entries` 테이블을 쓸 수 있고 `entries`의 제목·본문을 색인한 FTS5 가상 테이블 `fts`로 전문 검색도 할 수 있습니다.

```sql
SELECT rowid FROM fts WHERE fts MATCH '다파글리플로진';
```

### 식약처 허가 품목 SQLite

식약처 허가 품목은 [mfds.db.gz](https://github.com/RxCodeLab/korea-drug-reimbursement-criteria/releases/download/mfds-latest/mfds.db.gz)로 공개됩니다. 매주 토요일 전 품목을 다시 받아 만들며 압축을 풀면 SQLite 파일입니다.

| 테이블 | 내용 |
| --- | --- |
| `products` | 품목기준코드, 제품명, 업체명, 성분, 허가일, 허가 상태와 취소일, EDI·ATC 코드 |
| `indications` | 효능·효과와 그 변경 이력(`revision_no` 0이 현재) |
| `usages` | 용법·용량과 그 변경 이력(`revision_no` 0이 현재, 공식 개정일은 `YYYYMMDD`) |
| `cautions` | 사용상의 주의사항(최근 전량 열거 시점의 현재 문서만) |
| `build_info` | 생성 시각, 주의사항을 받은 시각, 테이블별 행 수 |

용법·용량의 과거 이력은 실행마다 미수집 품목을 최대 200개씩 추가로 조회해 채웁니다.

### HIRA 단독 약제 기준 스냅샷 갱신

저장소 루트에 최신 HIRA 감사 인벤토리와 팝업·기준집 캐시(`data/hira_portal/`), L1 약제 원장(`data/items/mohw_drug.jsonl`), 복지부 정규화 자료를 갖춘 뒤 `python -m drug_criteria.cli.hira_drug --refresh --as-of YYYYMMDD`를 실행합니다. 생성된 `data/hira_drug_baselines.json`과 `data/hira_drug_baselines.manifest.json`의 수록·제외 목록, 원문, 분류 및 시행일 근거의 변경을 함께 검토합니다. 변경을 승인한 경우에만 `drug_criteria/verify/hira_snapshot.py`의 `REVIEWED_AS_OF`와 `REVIEWED_MEMBERSHIP`을 갱신합니다. 팝업별 상태와 근거 해시는 `membership_claims(rows, manifest)`로 계산할 수 있습니다. 이후 아래의 정규화·검증·빌드 명령으로 확인합니다. 감사 캐시가 없는 기본 빌드도 코드에 고정된 검토 기록을 대조합니다.

## 로컬 실행

아래의 모든 `python -m` 명령은 저장소 루트에서 실행합니다. HWP 첨부를 읽으려면 `rhwp` v0.8.4가 필요합니다. `RHWP_BIN`으로 실행 파일을 지정할 수 있습니다.

```bash
python -m pip install -r requirements.txt pytest pyyaml
python -m pytest -q
node --test tests/*.test.js

LAW_OC=… python -m drug_criteria.cli.fetch_law        # [--changes-since YYYYMMDD]
DATA_GO_KEY=… python -m drug_criteria.cli.fetch_mfds  # [--full | --changes-since YYYYMMDD]
python -m drug_criteria.cli.ingest && python -m drug_criteria.cli.verify && python -m drug_criteria.cli.build_site
python -m drug_criteria.cli.search 다파글리플로진 --no-open
python -m drug_criteria.cli.outline_export
python -m drug_criteria.cli.audit_attachment_cache --rescan
python -m drug_criteria.cli.build_mfds_db --output data/mfds.db
```

원본 캐시 재검사는 설정된 인증정보로 `raw_benefit`와 `raw_hira`의 첨부파일을 검사하고 텍스트의 인증 주소도 확인합니다. `--data-dir`로 복원 캐시의 상위 경로를 지정할 수 있습니다.

빌드 결과는 `public/`에, 고시별 구조 내보내기는 `data/outline/`에 생성됩니다. 별도 미리보기에는 `python -m drug_criteria.cli.build_site --output 새_디렉터리`를 사용합니다.

## 로컬 규칙 검토

`data/rules/`에 대상 목록 `pilot_set.json`, 두 차례의 작업 지시
`DRAFTING_BRIEF.md`와 `DRAFTING_BRIEF_v2.md`, 독립 초안 디렉터리
`drafts/{sol,terra}/`와 `drafts_v2/{sol,terra}/`를 둔다.
각 초안은 `item_id`와 `revision_id`로 연결하며 두 초안의 인용을 같은 L1 개정본에 대조한다.
비교 보고서에는 불일치, 명시된 모호성, 수치 경계에서 결과가 갈리는 사례가 펼쳐져 있다.
일치 항목은 접힌 상태에서 참고할 수 있다. 검토 보고서와 판정은 `data/rules/reviews/`에 보관한다.

```sh
python -m drug_criteria.cli.rules pilot --round drafts_v2
python -m drug_criteria.cli.rules compare 초안_A.json 초안_B.json --series mohw_drug --as-of 20261203
python -m drug_criteria.cli.rules evaluate 규칙.json 사실.json --l1 data/items/mohw_drug.jsonl --as-of 20261203
```

`pilot`은 `--review-dir`과 `--items`로 복원 자료를 읽을 수 있다.
L1 인용과 MFDS 성분 필드에 기반한 L2 별칭은 자동 적용한다.
`compare`는 `data/rules/aliases.json`에서, `pilot`은 검토 디렉터리의 같은 파일에서 별칭 후보를 읽는다.
구조는 개정 ID → 조건 종류 → 이름 → 대응값이다. 대응값이 문자열이면 미확인 후보로 취급한다.
사용자가 확인한 항목은 대응값을 `{"target": "대응 이름", "confirmed_by_user": "YYYYMMDD"}` 형식으로 기록한다.
확인 전에는 해당 불일치 행에 별칭 후보를 표시하고 검토 목록에 둔다.
Python 비교 함수는 패키지 스키마와 L2 별칭을 기본으로 사용하며, `aliases={}`를 전달하면 별칭 적용을 끈다.
실제 초안 회귀는 검토 디렉터리의 `expectations.json`을 읽으며 `RULE_REVIEW_DIR`과 `RULE_L1_DIR`로
입력 위치를 바꿀 수 있다. R9/G4 제외 검사는 기본적으로 검토 디렉터리의
`reviews/review_R9_G4_decisions.md`를 읽고, `RULE_REVIEW_DECISIONS`로 경로를 바꿀 수 있다.

규칙 변경을 스테이지에 올린 뒤 커밋하기 전에 로컬에서 다음 검사를 실행한다.

```sh
python -m drug_criteria.cli.rules audit-tracked
```

초안, 별칭, 기대값의 고유 문자열을 Git 추적 파일 전체와 스테이지의 추가 행에서 검사한다.
일치하면 위치를 출력하고 종료 코드 1을 반환한다. 복원 자료 경로는 `--review-dir`과 `--items`로 지정할 수 있다.

## 오프라인 시맨틱 검색 미리보기

로컬에 갖고 있는 Xenova multilingual-e5-small 고정 모델과 Transformers.js 3.8.1
`dist/`를 사용한다. 모델 디렉터리에는 `config.json`, `tokenizer_config.json`,
`tokenizer.json`, `onnx/model_quantized.onnx`가 필요하다. Python 색인에는
NumPy, ONNX Runtime, tokenizers가 필요하다. `--input`은 네 계열의 L1 원장
디렉터리이며 기준일에 시행 구간에 속하는 `in_force` 행을 사용한다.

```sh
python -m drug_criteria.cli.embed_items --as-of 20261203 --input data/items \
  --model-dir "$model_dir" --output "$scratch/embeddings"
python -m drug_criteria.cli.build_semantic_preview --index "$scratch/embeddings" \
  --model-dir "$model_dir" --runtime-dir "$runtime_dir" --output "$scratch/preview"
python -m http.server 8766 --bind 127.0.0.1 --directory "$scratch/preview"
```

브라우저에서 `http://127.0.0.1:8766/`을 열면 문구 일치 결과가 먼저 나온다.
의미 후보는 로컬 브라우저 작업자가 임베딩을 계산한 뒤 이어서 표시한다.
