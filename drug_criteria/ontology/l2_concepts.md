# L2 개념 매핑 v1

[l2_mappings.json](l2_mappings.json)은 `schema_version`과 `mappings` 배열을 가진다. 배열의 각 행은 `kind`, `label`, `code_system`, `code`, `omop_concept_id`, `source`를 가진다.

| `kind` | `label`과 코드 | `source` |
|---|---|---|
| `ingredient` | 성분명과 로컬 MFDS 허가자료의 `main_item_ingr`에 인쇄된 대괄호 속 코드. 코드 체계는 `MFDS_MAIN_ITEM_INGR`. | 저장소 상대 경로 `path`, 필드 `field`, 필드 값 전체 `quote` |
| `diagnosis_code` | L1에 적힌 코드 또는 범위를 그대로 기록. 파일럿의 코드 체계는 `KCD`. | L3와 같은 `revision_id`, `start`, `end`, `quote` |
| `lab_analyte` | L1에 적힌 검사 항목명. `code_system`과 `code`는 `null`. | L3와 같은 L1 본문 인용 |

MFDS 허가 품목, 제품 보험코드, MFDS 성분 필드의 코드, HIRA 주성분코드를 각각의 식별자로 다룬다. 같은 성분명에 여러 코드가 확인되면 출처 품목별로 한 행씩 기록한다. 파일럿에는 시롤리무스의 자료 3건이 그 예로 들어 있다. 근거가 없는 성분 코드는 생략하거나 `null`로 남긴다. KCD 범위는 원문에 있는 문자열로 보존하며, L3의 `diagnosis_code` 조건은 입력된 코드에 대한 정확 일치를 사용한다. 범위와 하위코드의 포함 관계는 검증된 분류 자료와 별도 로직이 필요하다.

파일럿에서 확인한 로컬 OMOP 지식베이스에는 참고 자료와 색인이 있다. 사용할 어휘 릴리스의 코드 매핑을 확인하지 못해 `omop_concept_id`는 모두 `null`로 두었다. 이후 릴리스와 일치 근거가 확인되면 개념 ID와 어휘 출처를 함께 기록한다.

매핑 v1의 KCD 근거 버전은 각 L1 개정본 ID이며, MFDS 근거는 로컬 허가 품목의 식별자와 필드다.
이 파일럿에서 별도 분류판의 버전과 재배포 라이선스가 확인된 외부 어휘는 없다.
HIRA 성분코드, 보험코드, EDI, ATC, OMOP 변환을 추가할 때는 해당 배포본의 버전, 출처, 이용 조건을 매핑 근거에 함께 기록한다.
