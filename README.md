# Sindri

Sindri는 작은 MES(제조 실행 시스템)입니다. 작업지시, 스테이션 도착·출발, 품질 사건, 자재 계보를 기록합니다.

이름은 북유럽 신화에서 묠니르를 만든 드워프 대장장이 Sindri에서 땄습니다.

## 맡는 일

| 영역 | 원본을 가진 곳 |
| --- | --- |
| 작업지시·점유·계보·품질 사건 | Sindri |
| 설비 계층과 정의 | Bifrost |
| 측정값의 차량 귀속과 영향 차량 | Forseti |

"이 코일로 만든 차는?"은 Sindri가 계보로 답합니다. "이 체결기가 의심 구간에 작업한 차는?"은 Forseti가 답합니다. Sindri의 `hold` 명령은 스테이션 단위로 답합니다.

설비 id를 만들지 않습니다. Bifrost가 승인한 계층에 있는 스테이션만 받습니다. 시작할 때 승인 증명서(DSSE, in-toto)에서 제안자와 승인자의 Ed25519 서명을 확인합니다. 계층과 바인딩 파일이 승인된 바이트인지 SHA-256으로 확인합니다.

작업지시는 `operations` 필드에 `equipment`와 `joiningProcessId` 항목을 넣어, 해당 차량에 대해 스테이션의 각 공구가 실행할 체결 프로세스(OPC 40450-1)를 지정할 수 있습니다. 지정하는 공구는 Bifrost가 승인한 계층에서 스테이션 바로 아래에 있는 설비여야 하며, Sindri는 설비 ID를 임의로 만들지 않습니다. 실제 명령이 설비에 전달될 수 있는지는 Sindri가 아니라 Bifrost가 결정합니다.

`define-product` 명령은 차종마다 어떤 공구가 어떤 체결 프로세스를 맡는지 기록합니다. 다시 정의할 때마다 새 개정 번호가 붙습니다. `create-order`에 `model`을 넣으면 세 가지가 맞아야 하며, 하나라도 어긋나면 거부합니다. 차체가 계보에 기록되어 있어야 하고, 거기 적힌 차종이 같아야 하며, `operations`가 제품 정의와 일치해야 합니다. 작업지시는 검증에 쓴 개정 번호를 함께 보관합니다. 차체의 차종은 차체를 만드는 `transform` 명령의 `model` 필드로 넣습니다. 차종이 정해진 차체에는 `model`이 없는 작업지시를 내릴 수 없습니다.

다른 저장소와 코드를 공유하지 않습니다. 발행된 파일만 읽고 씁니다.

## 기록 방식

기록은 추가만 하는 파일 `journal.jsonl` 하나에 남습니다. 명령 하나와 그 명령이 만든 기록이 한 줄입니다. 디스크에 동기화한 뒤에 명령을 접수했다고 답합니다. 그래서 명령이 반만 기록되는 일이 없습니다.

각 줄은 앞줄의 SHA-256을 담습니다. 중간 줄이 바뀌면 시작하지 않습니다.

같은 `commandId`로 같은 명령을 다시 보내면 아무것도 바뀌지 않습니다. 내용이 다르면 거부합니다.

틀린 출발 시각은 고쳐 쓰지 않습니다. EPCIS 방식대로 틀린 사건에 오류를 선언하고 새 사건을 추가합니다.

시험은 이름을 붙인 106개 시점(기록 중 88, 내보내기 중 18)에서 프로세스를 강제 종료하고 다시 실행합니다. 그 뒤 중단 없이 실행한 결과와 바이트가 같은지 확인합니다.

## 작업 허가

`issue-permit` 명령은 `unitId`와 `equipment`를 받아 차량이 지금 서 있는 스테이션의 공구에 대한 작업 허가를 발급합니다. 그 공구의 작업이 적힌 실행 중 작업지시와, 그 스테이션에 도착해 아직 떠나지 않은 방문이 있어야 발급됩니다. 도착 사건과 공구의 조합 하나에 작업 허가는 한 번만 발급합니다. 작업 허가는 `permits.jsonl`에 한 줄에 CloudEvents 1.0 사건 하나로 내보내며, 작업 허가가 없으면 이 파일을 만들지 않습니다. 사건의 `type`은 `sindri.work-permit.recorded`, `source`는 `urn:sindri:<stream>`, `dataschema`는 `urn:bifrost:schema:work-permit:1.0.0`입니다. `data` 필드에는 `orderId`, `unitId`, `equipment`, `joiningProcessId`, `arrivalEventId`만 들어갑니다.

`attest` 명령은 Bifrost `command-proposal/v3` DSSE 봉투의 페이로드 바이트를 그대로 둔 채 제안자 서명 옆에 Sindri의 Ed25519 서명을 더해 공동 서명합니다. 서명 전에는 제안자 서명이 하나뿐이고 유효하며, 신뢰 키 파일에 등록되어 있고 Sindri 키가 아닌지 확인합니다. 이어서 `approvedBy`, 스트림, 기록에 있는 작업 허가와 바이트가 같은지, 대상 설비와 `joiningProcessId`, 만료 여부, 차량 이탈 여부를 검증합니다. 공동 서명은 `journal.jsonl`에 기록하고 동기화한 뒤에 출력 파일로 씁니다. 작업 허가 하나는 명령 하나에만 유효하며, 거부된 제안은 아무것도 기록하지 않고 종료 코드 1로 끝납니다. 완전히 같은 제안을 다시 보내면 새로 기록하지 않고 같은 서명을 돌려줍니다. 명령이 실제 설비에 도달할지 결정하는 일은 Sindri가 아니라 Bifrost가 맡습니다.

```bash
python -m sindri --data data $RELEASE export --out out
python -m sindri --data data $RELEASE attest proposal.json --as sindri --key sindri.key --out signed.json
```

## 계보

코일 → 패널 → 차체를 EPCIS 2.0의 `ObjectEvent`와 `TransformationEvent` 필드 이름으로 기록합니다. 형식은 `sindri/schemas/genealogy-1.1.0.schema.json`이며, 1.0.0의 모든 사건은 1.1.0에서도 유효합니다.

조회 결과는 확정(confirmed)과 후보(candidate)로 나뉩니다. 모든 구간에서 자재를 낱개로 식별했고 각 구간의 투입이나 산출이 하나뿐이면 확정입니다. 로트로만 아는 구간을 지나면 후보입니다.

## 운반구와 도장

`load-carrier`와 `unload-carrier`는 차체가 스키드에 언제 올라가고 언제 내려왔는지 기록합니다. EPCIS `AggregationEvent`의 ADD와 DELETE로 남습니다.

`paint`에는 차체가 아니라 스키드를 넣습니다. Sindri는 그 시각에 해당 스키드에 실려 있던 차체를 찾아 도막을 기록합니다(EPCIS `ObjectEvent`). `sindri:paint` 확장 필드에 스키드, 배치, 색상, 도막 번호, 재도장 사유가 들어갑니다. 재도장해도 차체 ID는 바뀌지 않습니다. 도료 배치는 먼저 `receive-paint`로 입고되어 있어야 합니다.

`read-identity`는 Sindri 밖의 판독기가 읽은 스키드와 차체 정보를 받습니다. 기록과 다르면 사건에 `disposition` `mismatch_instance`가 붙습니다. 판독은 기록을 바꾸지 않고 조회 결과만 바꿉니다.

`correct-carriers`는 사람이 특정 시각부터 각 스키드가 어느 차체를 실었는지 바로잡는 명령입니다. 잘못된 사건은 오류로 선언하고 새 사건을 추가해 도막을 맞는 차체로 옮깁니다. 판독 결과와 어긋나는 정정은 거부합니다. 판독 자체가 잘못되었다면 `withdraw-reading`으로 철회합니다.

| 상황 | 도료 배치의 답 |
| --- | --- |
| 배치가 하나이고 앞뒤 판독이 기록과 일치하거나 판독이 없음 | 확정 |
| 한 도막에 두 배치를 사용 | 두 배치 모두 후보 |
| 도막 앞뒤의 판독이 기록과 불일치 | 후보. 판독된 다른 차체에도 후보로 답합니다 |
| 정정 이후 | 옮겨진 차체에 확정 |

코일에서 차체로 이어지는 연결은 스키드를 거치지 않으므로, 스키드가 뒤바뀌어도 확정 상태로 남습니다.

## 부품과 문

`receive-parts`는 부품 id에 부품 번호를 붙여 입고를 기록합니다. `install`과 `remove`는 어느 스테이션에서 언제부터 언제까지 무엇에 어떤 부품을 달거나 뗐는지 남깁니다. 이 기록은 EPCIS 2.0 `AssociationEvent`로 저장하며, 업무 단계는 CBV의 `installing`과 `removing`입니다. 스키드에 싣는 일은 기존처럼 `AggregationEvent`로 남깁니다. 형식은 `sindri/schemas/genealogy-1.3.0.schema.json`을 쓰며, 다른 사건은 전과 같은 버전으로 내보냅니다.

부품에도 부품을 달 수 있습니다. 떼어 낸 문은 문 스테이션에서 유리 기구를 답니다. 그동안 차는 다른 스테이션에서 작업을 받습니다. 뗀 부품은 원래 달려 있던 차에만 다시 답니다.

`define-product`에 `parts`를 넣으면 차종마다 부품 번호, 개수, 다는 스테이션, 어느 부품에 들어가는지(`into`)를 정합니다. 작업지시는 검증에 쓴 개정의 부품표를 보관합니다.

패널로 만든 사이드나 문은 `transform`으로 기록합니다. 산출 부품의 번호는 `partNumber`에 적고 `station`과 `startedAt`도 함께 넣습니다. 한 명령은 부품만 만들며, 사용하는 패널은 작업을 시작할 때 이미 있어야 합니다. 만든 부품은 입고한 부품과 같이 `install`로 답니다. `trace`는 코일과 패널에서 부품을 거쳐 차까지 이어집니다. 형식은 `sindri/schemas/genealogy-1.6.0.schema.json`입니다.

`trace`는 지금 달려 있는 부품을 `madeOf`와 `madeInto`에 담아 보여 줍니다. 부품을 달고 뗀 이력은 `assembly`에 시간순으로 나타납니다.

| 상황 | 결과 |
| --- | --- |
| 부품표에 없는 부품이나 정해지지 않은 스테이션 | 거부 |
| 다른 차에서 뗀 부품 | 거부 |
| 차가 그 스테이션에 있지 않은 시간의 작업 | 거부 |
| 부품이 빠진 차의 작업지시 종료 | 거부 |
| 차에서 떨어진 부품을 작업하는 스테이션의 품질 사건 | 그 부품이 달린 차는 확정, 부품이 아직 떨어져 있으면 후보 |

차를 스캔하는 스테이션에서도 부품을 만들 수 있습니다. 그런 스테이션의 품질 사건을 `hold`로 조회하면 의심 구간에 안에 있던 차와 그때 만든 부품이 달린 차를 함께 답합니다. 부품 때문에 답에 든 차는 `holdingParts`에도 나옵니다.

## 작업 위치와 품질 사건

`transform`과 `paint` 명령에 `station`과 `startedAt`을 넣으면 작업한 스테이션과 시작 시각이 사건에 남습니다. 두 값은 함께 넣거나 함께 뺍니다. 사건에는 `readPoint`와 `sindri:startTime`으로 기록하며 형식은 `genealogy-1.2.0.schema.json`입니다. 위치가 없는 사건은 계속 `1.1.0`으로 내보냅니다.

스테이션에서 차체를 만드는 `transform`은 차체를 하나만 만들고, 그 스테이션의 도착과 출발도 함께 기록합니다. Forseti는 이 점유 기록과 로봇 신호를 맞춰 어느 로봇이 작업한 차체인지 판정합니다.

`hold`의 답은 구역마다 다릅니다. 점유 기록이 있는 스테이션은 의심 구간에 있던 차량을 답합니다. 프레스와 도장처럼 차체를 직접 스캔하지 않는 구역은 그 시간에 한 작업을 계보로 따라가 차체를 찾고 `confirmed`와 `candidate`로 나눕니다.

| 작업 | 답 |
| --- | --- |
| 작업 시간이 의심 구간 안에 모두 들어감 | 확정 |
| 일부만 겹침 | 후보 |
| 같은 종류의 작업인데 위치 기록이 없음 | 후보 |
| 의심 구간이 시작하는 시각에 끝난 작업 | 해당 없음 |

그 스테이션에 기록된 작업이 하나도 없으면 빈 목록 대신 거부하고 종료 코드 1로 끝냅니다.

## 검사와 출하

`define-product`에 `inspections`를 넣으면 차종마다 검사 항목과 검사할 스테이션을 정합니다. 측정 항목에는 EPCIS가 정한 UN/CEFACT 코드 단위를 넣고, 하한이나 상한을 하나 이상 함께 넣습니다. 작업지시는 검증에 쓴 개정의 목록을 보관합니다. 스테이션에 있는 차의 측정값이나 합격 여부는 `inspect`로 기록하며, 측정값의 합격 여부는 Sindri가 작업지시의 한계와 비교해 정합니다. 불합격 항목의 수리는 `rework`로 기록합니다.

모든 항목의 마지막 검사가 합격이어야 작업지시를 끝내고 `ship`으로 출하할 수 있습니다. 불합격은 그 항목을 수리하고 다시 검사해 합격해야 풀리며, 수리 없이 다시 재는 것은 인정하지 않습니다. `doubtedBy`로 정하지 않은 검사는 그 뒤에 부품을 달거나 떼면 무효가 됩니다. 품질 사건으로 보류된 차는 `clear-unit`으로 확인을 기록해야 출하할 수 있고, 사건이 개정되면 다시 확인해야 합니다. `hold`는 확인한 차(`cleared`)와 이미 출하한 차(`shipped`)도 알려 줍니다.

`inspections` 항목에 `doubtedBy`를 넣으면 나중에 어떤 부품과 도장 층을 작업했을 때 그 검사를 다시 해야 하는지 정합니다. `parts`에는 부품 번호를, `coats`에는 층 이름을 빈 목록이더라도 모두 적어야 하며, 정의에 없는 이름은 거부합니다. 부품 안에 들어가는 부품을 달거나 떼면 바깥 부품의 작업으로도 치고, `doubtedBy`가 없으면 나중에 한 모든 부품 작업과 도장이 그 검사를 무효로 만듭니다. 예를 들어 차체 간격 검사는 도장 뒤에도 유효하지만, 문을 떼었다 달면 다시 해야 합니다.

이 기록은 EPCIS 2.0 `ObjectEvent`이며 업무 단계는 CBV의 `inspecting`, `repairing`, `shipping`입니다. 측정값은 `sensorElementList`에 담고, 형식은 `sindri/schemas/genealogy-1.4.0.schema.json`입니다.

## 공구 점검

공구가 점검에서 불합격하면 직전에 합격한 점검 뒤로 이 공구가 작업한 차를 찾아야 합니다. 합격한 순간 공구가 세고 있던 값은 나중에 구할 수 없습니다. 그래서 `check-tool`은 합격 여부와 관계없이 모든 공구 점검을 기록합니다. 설비, 자산 번호, 점검 계기, 절차, 결과와 함께 공구가 센 작업 횟수(`operationCycles`, `readAt`, `quality`, `source`, 선택 항목 `resultId`)를 남깁니다. 횟수를 읽지 못하면 `counter`는 `null`이 되며 점검 자체는 유효합니다. 각 결과는 단위와 한계가 있는 값이나 `passed`로 기록합니다. Sindri는 점검 절차를 갖고 있지 않으므로 한계를 값과 함께 기록하고, 값을 한계와 비교합니다.

이 사건은 차의 검사와 마찬가지로 `bizStep`이 `inspecting`이고 `disposition`이 `conformant` 또는 `non_conformant`인 EPCIS 2.0 `ObjectEvent`입니다. `epcList`에는 공구의 자산 번호가 들어갑니다. `reading`이 없는 점검과 그 점검을 거둔 기록은 `sindri/schemas/genealogy-1.7.0.schema.json` 형식으로 내보냅니다. `reading`이 있는 점검과 그 점검을 거둔 기록은 `sindri/schemas/genealogy-1.8.0.schema.json` 형식으로 내보내고, 다른 사건은 전과 같은 버전입니다. `operationCycles`는 OPC 40001-1 14.2절의 `OperationCycleCounter`이며, 공구가 멈춰 있다가 돌기 시작할 때마다 1씩 오릅니다.

`withdraw-check`는 점검을 오류로 선언하며, 누가 어떤 이유로 거두는지 함께 기록합니다. 점검 계기가 틀렸던 것으로 밝혀져 합격한 점검을 거둘 때도 이 명령을 씁니다. `link-check`는 `tool-check-failed` 사건의 현재 개정과 불합격한 점검을 잇습니다. 직전에 합격한 점검은 사람이 고르지 않고 Sindri가 찾습니다. 합격한 점검이 없거나, 그사이에 같은 자리에서 다른 공구를 점검했거나 이 공구를 다른 자리에서 점검했다면 `null`이 됩니다. 연결은 `incident-checks.jsonl`에 내보내며 형식은 `sindri/schemas/incident-check-1.0.0.schema.json`입니다.

사건이 개정되거나, 이어 둔 불합격 점검이 거두어지거나, 직전 합격 점검이 달라지면 연결이 더는 유효하지 않아 다시 이어야 합니다. 철회한 사건에는 점검을 이을 수 없습니다. 그 밖의 점검이나 단절이 등록되거나 거두어지면 연결은 그대로이고 횟수의 답만 달라질 수 있습니다.

자산 번호가 같아도 횟수를 세는 구성품은 교체될 수 있습니다. 그러면 두 횟수의 차이는 작업 횟수가 아닙니다. 그래서 `check-tool`은 선택 항목 `reading`을 받습니다. `reading`에는 서버에서 읽은 시각(`observedAt`)과 구성품의 식별 정보(`identity`: `productInstanceUri`, `serialNumber`, `manufacturer`, `model`)를 담습니다. 이름은 OPC 40001-1 8절의 `Identification`을 따릅니다. 값이 있었지만 남기지 못한 항목은 `unread`에 까닭(`bad-quality` 또는 `not-printable`)과 함께 적습니다. 값이 `null`인데 `unread`에 없으면 구성품이 주지 않는 항목입니다. `source`에는 읽은 원본의 digest를 반드시 적어야 하고, `counter`가 있으면 `counter`의 `source`와 같아야 합니다. `reading`이 있으면 횟수의 시각(`readAt`)이나 서버에서 읽은 시각(`observedAt`)이 명령을 받은 시각보다 늦어도 점검을 거부하지 않습니다.

구성품을 바꾸거나 횟수를 초기화한 사실은 사람이 `report-counter-break`로 등록합니다. 정확한 시각을 모르면 그랬을 수 있는 구간을 `happenedFrom`과 `happenedTo`에 넓게 적습니다. 잘못 등록한 것은 `withdraw-counter-break`로 거둡니다. 기록은 `counter-breaks.jsonl`에 내보냅니다. 형식은 `sindri/schemas/counter-break-1.0.0.schema.json`입니다. 등록한 단절이 없어도 이 파일은 빈 채로 늘 있습니다. 파일을 잃어버린 것과 단절이 없는 것을 구분하기 위해서입니다.

`checks <incident>`는 두 점검과 횟수의 차이를 알려 줍니다. `operationCycles`는 확정된 차이입니다. 두 점검에서 읽은 `productInstanceUri`가 같고, 두 점검을 읽은 시각을 알며, 기록에 반대되는 것이 없을 때만 값이 있습니다. `unverifiedCycles`는 같은 구성품이라는 근거가 부족할 때의 차이와 그 이유를 담습니다. `productInstanceUri`를 주지 않는 공구는 확정된 답이 나오지 않습니다. 두 항목 가운데 많아야 하나에만 값이 있습니다. 두 점검 중 하나라도 횟수를 읽지 못했거나 품질이 좋지 않으면 `operationCycles`와 `unverifiedCycles`가 둘 다 `null`이고 `why`에 이유가 있습니다. 이 공구나 이 자리에 등록된 단절이 두 점검 사이에 걸치거나, 다른 구성품이 보였거나, 횟수나 읽은 순서가 어긋나도 마찬가지입니다. 이 공구나 이 자리의 다른 점검도 두 읽기 사이에 횟수를 읽었을 수 있으면 함께 봅니다. `contradictions`에는 기록끼리 어긋난 것과 의심 구간이 직전 합격보다 늦게 시작한 것을 적습니다. 의심 구간의 모순은 숫자를 막지 않습니다. `notes`에는 답을 막지 않지만 사람이 알아야 할 것을 적습니다.

기록에 없는 교체나 초기화는 Sindri가 알 수 없습니다. 구성품을 바꾸거나 횟수를 초기화하면 사람이 단절을 등록해야 합니다. 점검을 거두면 그 점검의 읽기도 판정에서 빠집니다. 거둘 때는 그사이에 구성품을 바꿨는지 확인하고, 바꿨으면 단절을 등록합니다.

보류(`hold`)와 출하(`ship`)는 이 기록을 읽지 않습니다. 횟수를 근거로 보류가 풀리는 차량은 없습니다.

## 도장 층과 건조

`define-product`에 `coats`를 넣으면 차종마다 칠할 층을 아래부터 순서대로 정합니다. 층마다 칠하는 스테이션을 적고, 굽는 층에는 건조로 스테이션과 최소 시간(초)을 함께 적습니다. 작업지시는 만들 때의 목록을 보관합니다.

`paint`의 `layer`에는 층 이름을 적습니다. 목록에 없는 층, 정하지 않은 스테이션, 아래층이 아직 없는 층은 거부합니다. 칠한 횟수는 층마다 세며, 같은 층을 다시 칠하려면 `repaintReason`이 있어야 합니다.

빠진 층이 있거나 아래층을 다시 칠한 뒤 위층을 다시 칠하지 않았으면 작업지시를 끝낼 수 없습니다. 마지막으로 칠한 뒤 건조로에 머문 시간이 모자랄 때도 마찬가지입니다. 머문 시간은 건조로의 도착과 출발 기록으로 계산하며, `doubtedBy`로 정하지 않은 검사는 다시 칠하면 무효가 됩니다.

`trace`의 `coats`는 차마다 층과 도료 배치를 알려 줍니다. 건조로의 품질 사건을 `hold`로 물으면 의심 구간에 그 안에 있던 차를 모두 답합니다. 층이 있는 기록의 형식은 `sindri/schemas/genealogy-1.5.0.schema.json`입니다.

## 스테이션 용도

승인된 릴리스에 `payload/data/station-use-0.json`이 있으면 Sindri는 그 파일로 스테이션의 용도를 정합니다. `scannedStations`는 차의 도착과 출발을 기록하는 곳이고, `toolStations`는 작업지시로 공구를 지정할 수 있는 곳입니다. `capacities`는 한 번에 여러 대가 머무는 곳의 대수입니다.

파일의 해시와 서명은 Bifrost가 승인한 것이어야 합니다. 승인된 계층에 없는 스테이션이 있거나 파일이 둘이면 시작하지 않습니다.

파일이 없는 릴리스에서는 스트림 이름과 같은 라인의 스테이션이 도착·출발과 공구를 맡으며, 한 스테이션에 한 대만 들어갑니다.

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

`examples/paint.jsonl`은 첫 도막 이후 두 차체의 스키드가 뒤바뀐 예제이며, `examples/paint-correction.jsonl`이 이를 바로잡습니다.

```bash
python -m sindri --data paint $RELEASE apply examples/paint.jsonl
python -m sindri --data paint $RELEASE trace urn:sindri:paint:R2
python -m sindri --data paint $RELEASE apply examples/paint-correction.jsonl
python -m sindri --data paint $RELEASE trace urn:sindri:paint:R2
```

종료 코드는 다음과 같습니다.

- `0`: 완료
- `1`: 명령 거부
- `2`: 승인 파일이나 기록 파일에 문제가 있음

## 변경 기록

설비를 왜 바꾸는지, 어떤 안을 검토했는지, 무엇을 골랐는지를 다음 다섯 명령으로 기록합니다. 형식은 `sindri/schemas/change-1.0.0.schema.json`입니다.

| 명령 | 용도 |
| --- | --- |
| `open-change` | 물음과 설비를 적어 변경 기록을 시작합니다. |
| `propose-option` | 안 하나를 제안합니다. |
| `decide-change` | 변경에 대한 결정을 기록합니다. |
| `report-change` | 설비에서 발견한 변경을 보고합니다. |
| `link-incident` | 품질 사건을 연결합니다. |

안마다 제안자, 요약, 이유, 기대 효과(`measure`와 `up`, `down`, `same` 중 하나인 `direction`), 대상(`model`과 `joiningProcessId`)을 적습니다. 체결 프로세스를 바꾸지 않는 안은 대상이 `null`입니다. 결정에는 채택한 안, 결정한 역할, 이유, 채택하지 않은 안마다의 이유(`notAdopted`), 효과를 확인할 방법(`check`의 `compare`, `records`, `passes`, `refuseIf`)을 적고, 안이 하나뿐이면 다른 안이 없었던 이유(`noOtherOption`)를 적습니다. 아무 안도 채택하지 않을 수 있으며, 안을 낸 역할은 그 안을 채택할 수 없고 결정 뒤에는 안을 더하거나 고칠 수 없습니다.

`define-product`에 `changeId`를 넣으면 채택된 안대로만 정의를 개정합니다. 대상 차종과 공구, 체결 프로세스가 다르거나 다른 것이 함께 바뀌거나 제안 뒤에 정의가 이미 바뀌었으면 거부하며, 변경 하나로 정의를 한 번만 개정합니다. 작업지시는 개정 번호를 가지고 작업 허가와 공동 서명은 작업지시를 따르므로, 명령을 손으로 변경에 연결하지 않습니다.

`report-change`는 태그 이력에서 관측된 변경(`tag`, `from`, `to`, `after`, `until`)에 번호를 붙입니다. 관측된 변경 하나에 번호는 하나입니다. 이유를 모르면 `null`로 두고, 기대 효과를 적을 수 없으며 채택된 변경이 되지 않습니다. 변경이 기록되면 `export`가 `changes.jsonl`, `products.jsonl`, `orders.jsonl`, `attestations.jsonl`을 추가로 쓰며, 변경이 없으면 내보내는 파일은 전과 같습니다.

## 신설 논의 기록

공장이 생기기 전에는 Bifrost가 승인한 릴리스가 없습니다. 그런데 되돌리기 어려운 결정은 대부분 이때 나옵니다. `python -m sindri.planning --data 폴더 --site 사이트`는 승인 릴리스 없이 논의와 결정을 따로 둔 기록에 남깁니다. 기록 하나는 사이트 하나에 속합니다.

받는 명령은 `open-change`, `propose-option`, `decide-change` 셋입니다. 안과 결정의 규칙은 '변경 기록' 절과 같습니다. 다만 안에 대상(`target`)을 적지 않고, 설비는 앞으로 쓸 계획인 경로로 적습니다.

내린 결정은 고치지 않습니다. 조건이 바뀌면 새 물음을 열고 `follows`에 앞 물음의 번호를 적습니다. 앞에서 고르지 않은 안과 그 이유는 그대로 남아 있으며, 이 필드가 있는 형식은 `sindri/schemas/change-1.1.0.schema.json`입니다. `apply`는 명령을 기록하고, `export`는 `changes.jsonl`을 씁니다. `why`는 물음 하나가 어떻게 이어져 왔는지와 지금 유효한 결정인지를 보여 줍니다.

## 서명한 기록의 끝

기록의 각 줄에는 앞줄의 해시가 있어 중간을 고치면 드러나지만, 끝에서 몇 줄을 지운 것은 해시만으로 알 수 없습니다. `sign-head --as 이름 --key 키 --out 파일`은 지금까지의 기록 전체의 해시와 줄 수를 Ed25519로 서명한 파일을 씁니다. 이 파일을 다른 사람이 보관합니다.

`check-head 파일 --signed-by 이름 --head-keys 공개키파일`은 그때의 줄이 지금도 그대로 있는지, 그 뒤로 몇 줄이 늘었는지 알려 줍니다. 줄이 없어졌거나 바뀌었으면 종료 코드 1로 끝납니다. 형식은 DSSE 봉투에 담은 in-toto Statement이며, 신설 논의 기록과 운영 기록(`python -m sindri`) 모두에 쓸 수 있습니다.

## 내보내는 파일

`occupancy.jsonl`(점유), `incidents.jsonl`(품질 사건), `genealogy.jsonl`(계보), `permits.jsonl`(작업 허가)을 내보냅니다. 한 줄이 CloudEvents 1.0 사건 하나입니다. `time`은 일어난 시각, 확장 속성 `knownat`은 Sindri가 접수한 시각입니다.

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
| in-toto Statement v1, DSSE | 서명한 기록의 끝 |

## 라이선스

Apache-2.0
