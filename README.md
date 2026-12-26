# Sindri

Sindri는 작은 MES(제조 실행 시스템)입니다. 작업지시, 스테이션 도착·출발, 품질 사건, 자재 계보를 기록합니다.

이름은 북유럽 신화에서 묠니르를 만든 드워프 대장장이 Sindri에서 땄습니다.

## 맡는 일

| 영역 | 원본을 가진 곳 |
| --- | --- |
| 작업지시·점유·계보·품질 사건 | Sindri |
| 설비 계층과 정의 | Bifrost |
| 측정값의 차량 귀속과 영향 차량 | Forseti |

"이 코일로 만든 차는?"은 Sindri가 계보로 답합니다. "이 체결기가 의심 구간에 작업한 차는?"은 Forseti가 답합니다. Sindri의 `hold` 명령은 의심 구간에 그 스테이션에 있던 차량까지만 알려 줍니다.

설비 id를 만들지 않습니다. Bifrost가 승인한 계층에 있는 스테이션만 받습니다. 시작할 때 승인 증명서(DSSE, in-toto)에서 제안자와 승인자의 Ed25519 서명을 확인합니다. 계층과 바인딩 파일이 승인된 바이트인지 SHA-256으로 확인합니다.

작업지시는 `operations` 필드에 `equipment`와 `joiningProcessId` 항목을 넣어, 해당 차량에 대해 스테이션의 각 공구가 실행할 체결 프로세스(OPC 40450-1)를 지정할 수 있습니다. 지정하는 공구는 Bifrost가 승인한 계층에서 스테이션 바로 아래에 있는 설비여야 하며, Sindri는 설비 ID를 임의로 만들지 않습니다. 실제 명령이 설비에 전달될 수 있는지는 Sindri가 아니라 Bifrost가 결정합니다.

다른 저장소와 코드를 공유하지 않습니다. 발행된 파일만 읽고 씁니다.

## 기록 방식

기록은 추가만 하는 파일 `journal.jsonl` 하나에 남습니다. 명령 하나와 그 명령이 만든 기록이 한 줄입니다. 디스크에 동기화한 뒤에 명령을 접수했다고 답합니다. 그래서 명령이 반만 기록되는 일이 없습니다.

각 줄은 앞줄의 SHA-256을 담습니다. 중간 줄이 바뀌면 시작하지 않습니다.

같은 `commandId`로 같은 명령을 다시 보내면 아무것도 바뀌지 않습니다. 내용이 다르면 거부합니다.

틀린 출발 시각은 고쳐 쓰지 않습니다. EPCIS 방식대로 틀린 사건에 오류를 선언하고 새 사건을 추가합니다.

시험은 이름을 붙인 106개 시점(기록 중 88, 내보내기 중 18)에서 프로세스를 강제 종료하고 다시 실행합니다. 그 뒤 중단 없이 실행한 결과와 바이트가 같은지 확인합니다.

## 계보

코일 → 패널 → 차체를 EPCIS 2.0의 `ObjectEvent`와 `TransformationEvent` 필드 이름으로 기록합니다. 형식은 `sindri/schemas/genealogy-1.0.0.schema.json`입니다.

조회 결과는 확정(confirmed)과 후보(candidate)로 나뉩니다. 모든 구간에서 자재를 낱개로 식별했고 각 구간의 투입이나 산출이 하나뿐이면 확정입니다. 로트로만 아는 구간을 지나면 후보입니다.

## 사용법

```bash
python -m pip install -e '.[dev]'
RELEASE="--release fixtures/line2 --approval fixtures/line2/approval.dsse.json --trusted-keys fixtures/line2/trusted-keys.jsonl"
python -m sindri --data data $RELEASE apply examples/line2/orders.jsonl examples/line2/scans.jsonl examples/line2/quality.jsonl examples/materials.jsonl
python -m sindri --data data $RELEASE export --out out
python -m sindri --data data $RELEASE hold inc-1
python -m sindri --data data $RELEASE trace urn:sindri:coil:C1
python -m pytest
```

`apply`는 여러 파일의 명령을 접수 시각 순서로 합쳐 기록합니다. 거부한 명령이 나오면 파일과 줄 번호를 알리고 멈춥니다. 그 앞의 명령은 기록된 채로 남습니다.

종료 코드는 다음과 같습니다.

- `0`: 완료
- `1`: 명령 거부
- `2`: 승인 파일이나 기록 파일에 문제가 있음

## 내보내는 파일

`occupancy.jsonl`(점유), `incidents.jsonl`(품질 사건), `genealogy.jsonl`(계보)을 내보냅니다. 한 줄이 CloudEvents 1.0 사건 하나입니다. `time`은 일어난 시각, 확장 속성 `knownat`은 Sindri가 접수한 시각입니다.

점유와 품질 사건의 본문은 Forseti가 발행한 스키마를 따릅니다. 이 저장소에 있는 스키마 사본은 승인된 바인딩에 적힌 SHA-256과 같아야 합니다.

Forseti의 `recordings assemble` 명령이 이 파일을 읽습니다.

## 따르는 표준

| 표준 | 쓰는 곳 |
| --- | --- |
| IEC 62264(ISA-95) | 작업지시, 자재 로트, 설비의 개념 |
| GS1 EPCIS 2.0 | 점유와 계보의 필드 이름 |
| OPC 10031-4 Job Control | 작업지시 상태 이름 |
| OPC 40450-1 Joining Systems | 체결 프로세스의 개념 |
| CloudEvents 1.0 | 내보내는 파일의 봉투 |

## 라이선스

Apache-2.0
