# Báo cáo Day 24 · Track 3 · Phạm Trung Kiên · 2A202603479

Fork: https://github.com/kienpham0607/K5-L3A-Track3-Day24-PhamTrungKien-2A202603479-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `b5c5cc8` (10/12/2026 12:05:17 +07:00, tức 05:05:17Z). Lần chạy `fault=...` đầu
tiên trong `results/runs.csv` có `at` = 05:05:26Z, sau commit này.

Cơ sở tính (đo ở lần chạy `--note "dev"` với server không lỗi, `workflow_sha` `dd3743e8bc82`):
100 case sinh **425 request** MCP (đúng 425 `server_calls`, 0 `cache_hits`). Server tiêm lỗi
`503` độc lập cho từng lời gọi với xác suất `F`. `RetryPolicy` mặc định thử tối đa **3 lần** cho
một request (`max_attempts=3`, tức tối đa 2 retry), nên với mỗi request:

- số retry kỳ vọng = `F + F²`; số lời gọi server kỳ vọng = `1 + F + F²`;
- xác suất hết lượt thử (request thất bại) = `F³`.

Agent của tôi gọi gateway bằng `try_call`: khi một nguồn vẫn lỗi sau 3 lần thử, agent **tự hạ cấp**
case thành `insufficient_evidence` / `needs_investigation` (in dòng `DEGRADED <case>` ra stderr)
thay vì để `GatewayError` lọt ra CLI. Vì vậy cột `fallback_cases` (chỉ đếm lỗi lọt ra CLI) dự kiến
luôn bằng 0; số case bị ảnh hưởng thật nằm ở `failures` và số dòng `DEGRADED`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 (0 case `DEGRADED`) | Không có lỗi tiêm: 425 request = 425 `server_calls`, không retry. |
| `fault=0.05` | khoảng 22 (khoảng 12–32) | 0 (0 case `DEGRADED`) | 425 × (0,05 + 0,0025) ≈ 22 retry; xác suất một request hỏng cả 3 lần là 0,05³ = 0,000125, kỳ vọng 425 × 0,000125 ≈ 0,05 request hỏng nên gần như chắc chắn không case nào bị hạ cấp; `server_calls` ≈ 447. |
| `fault=0.2` | khoảng 102 (khoảng 85–120) | 0 ở cột CLI; khoảng 3 case `DEGRADED` (1–6) | 425 × (0,2 + 0,04) ≈ 102 retry; 0,2³ = 0,008 nên kỳ vọng 425 × 0,008 ≈ 3,4 request hỏng hẳn, mỗi request hỏng làm một case dừng sớm và hạ cấp; `requests` giảm nhẹ dưới 425 (case dừng sớm không gọi tiếp), `server_calls` ≈ 525. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

Mọi số đo nằm trong khoảng dự đoán; không có dự đoán sai về hướng hay bậc độ lớn. Chỗ lệch:

- `fault=0.05`: dự đoán 22 retry và 447 `server_calls`, đo được 25 retry và 450 `server_calls`
  (lệch +3). Đây là dao động ngẫu nhiên: số retry gần như phân phối nhị thức, độ lệch chuẩn
  khoảng √(425 × 0,05) ≈ 4,6, nên +3 nằm trong 1 độ lệch chuẩn.
- `fault=0.2`: dự đoán khoảng 102 retry, 3,4 request hỏng, khoảng 525 `server_calls`; đo được 94
  retry, 2 request hỏng (2 case `DEGRADED`), 514 `server_calls`. Tôi đã ước lượng hơi cao vì hai
  lý do. (1) Ngẫu nhiên: độ lệch chuẩn của số retry ở `F=0,2` khoảng √(425 × 0,262) ≈ 10,6, nên
  94 thấp hơn kỳ vọng khoảng 0,8 độ lệch chuẩn. (2) Cơ chế: tôi tính trên 425 request, nhưng 2 case
  bị hạ cấp dừng sớm nên chỉ còn 420 request (case 013 mất 3 request, case 089 mất 2), tức có ít
  request hơn để lỗi rơi vào.
- `fallback_cases` = 0 ở cả 3 điều kiện, đúng như dự đoán: lỗi hết lượt retry được agent hạ cấp
  qua `try_call`, không lọt ra CLI.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `dd3743e8bc82` | 425 | 425 | 0 | 0 | 0 |
| `fault=0.05` | `dd3743e8bc82` | 425 | 450 | 25 | 0 | 0 |
| `fault=0.2` | `dd3743e8bc82` | 420 | 514 | 94 | 2 | 0 |

Ba lần chạy dùng cùng `workflow_sha`, mỗi lần khởi động lại `day24 mock-server --fault-rate F`.
Lượt `final` ban đầu dùng cùng mã băm với ba thí nghiệm. Sau rà soát, `workflow.py` chỉ
được sửa xuống dòng để hết lỗi lint; cấu trúc AST trước và sau giống nhau, không đổi logic.
Tôi chạy lại `final` với server mới, `fault-rate=0`, lúc `2026-12-10T05:28:53Z`,
`workflow_sha` `96191ae2998a`: 100 case, 425 request, 425 `server_calls`,
0 retry, 0 failure, 0 fallback. Đây là dòng cuối trong `results/runs.csv` và là lượt
được đóng gói để chấm. Cả 100 output giữ nguyên nội dung nghiệp vụ so với lượt `final`
ban đầu; evidence trong mục 3 được cập nhật theo lượt mới. Các dòng thí nghiệm cũ được giữ lại.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở `fault=0.05`, có 25 retry và 0 request thất bại:
  cả 425/425 request thành công (100 %), 0 case hạ cấp. Số retry không cho biết có bao nhiêu
  request cần thử lại, vì một request có thể dùng tới 2 retry. Ở `fault=0.2`, có 94 retry và
  2 request lỗi cả 3 lần (`failures` = 2); 418/420 request thành công (99,52 %). Không có cache hit,
  nên trong 514 `server_calls` có 418 lần thành công và 96 lần lỗi (18,68 %). Hai request hết
  lượt thử chiếm 6 lần lỗi; 90 lần lỗi còn lại thuộc các request cuối cùng thành công. Nếu đo
  theo số lần gọi lỗi nằm trong request được phục hồi thì tỉ lệ là 90/96 = 93,75 %, không phải
  lấy số retry chia cho số lần lỗi. Tỉ lệ request hỏng đo được là 2/420 = 0,48 %, cùng bậc với
  lý thuyết F³ = 0,8 %. Trong ba điều kiện đã đo, hạ cấp **bắt đầu xuất hiện ở `fault=0.2`**:
  kỳ vọng số request hỏng là 425 × F³, bằng 0,05 ở `F=0.05` và 3,4 ở `F=0.2`.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** `requests` đếm lời
  gọi logic của agent; `server_calls` đếm từng lần thử gửi tới server, kể cả lần thử lại sau
  `503`. Không có cache hit nên `server_calls − requests = retries`: ở `fault=0.05` là
  450 − 425 = 25 (+5,9 %), ở `fault=0.2` là 514 − 420 = 94 (+22,4 %). Ở `fault=0` hai số bằng nhau
  (425 = 425).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Hai case
  bị agent hạ cấp (cột CLI `fallback_cases` vẫn là 0 vì lỗi không lọt ra CLI):
  - `L3A_MOCK_013`: `get_order` lỗi cả 3 lần. Trace có `handoff SOURCE_UNAVAILABLE_GET_ORDER`
    (`error_kind=transient`). Output thành `insufficient_evidence` / `needs_investigation`,
    confidence 0,2, 0 evidence, hoàn 0 BRL. Ở lần `final`, case này là `duplicate_charge` hoàn
    126,33 BRL. Như vậy lỗi làm mất kết luận đúng và mất khoản hoàn, nhưng không sinh kết luận sai.
  - `L3A_MOCK_089`: `get_order` thành công, `get_order_items` lỗi cả 3 lần. Output là
    `insufficient_evidence`, confidence 0,2, chỉ trích ref của `get_order`. Ở lần `final`, case
    này là `unsupported_claim` (giao đúng hạn). Hạ cấp ở đây đẩy case sang người xử lý thay vì trả
    lời khách.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản, hệ naive crash 8 lần, hệ resilient 0 lần (7 OK, 4 FALLBACK có kiểm soát).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **`server_503_twice` (crash)**: naive chết ngay ở lời gọi đầu tiên (1 call, `RuntimeError ...
  503 service unavailable`). Resilient dùng 4 call và 2 retry rồi trả OK. Cơ chế sửa:
  `classify()` thấy marker `503`/`unavailable` trong `TRANSIENT_MARKERS` nên xếp lỗi là
  `ErrorKind.TRANSIENT`; `_call_with_retry` thử lại tối đa `RetryPolicy.max_attempts = 3` lần với
  backoff mũ + jitter (`RetryPolicy.delay`). Ở thí nghiệm `fault=0.2`, cùng cơ chế này thực hiện
  94 retry; kết quả là 418/420 request thành công, còn 2 request hết lượt thử và case bị hạ cấp.
- **`duplicate_calls` (gọi trùng)**: naive gửi 5 lời gọi tới server; resilient chỉ gửi 2, 3 lời
  gọi trùng được gộp (`dedup` = 3). Cơ chế sửa: `idempotency_key(case_id, tool, args)` cho cùng
  một request logic; kết quả đã có được trả từ `_results` (cache hit), lời gọi đang chạy được dùng
  chung qua `_inflight` (inflight join). Vì vậy server không cấp `evidence_ref` mới và không ghi
  audit thừa.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.
Ref lấy từ lần chạy `final`.

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`**: "I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What
happened?" Input không có `customer_id`.

- Coordinator: intent `GENERIC_PAYMENT` (khớp "paid"), giao `LOOKUP_ORDER` cho order-agent.
- order-agent gọi `get_order` → `found=false`, ref `ev_MOCK_7jc93qj6p34H7vBpfgIFTmSi-1uIyeFV`,
  `handoff ORDER_NOT_FOUND`. Vì khách nói đã trả tiền, coordinator giao `CHECK_PAYMENTS`.
- payment-agent gọi `get_payments` → `found=false` (warning "entity not found in source system"),
  ref `ev_MOCK_lwg2cdyAuTfcXxcWrqiNRKh7-TdHL_Mh`, `handoff PAYMENTS_NOT_FOUND`.
- Kết luận: `insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0 BRL, cause
  `ORDER_NOT_FOUND`, bên chịu trách nhiệm `unknown`, action `REQUEST_ORDER_DETAILS`,
  `ESCALATE_TO_MANUAL_REVIEW`. Verifier PASS.
- Vì sao không phải `unsupported_claim`: `unsupported_claim` cần **có** evidence nói ngược lời
  khách (ví dụ có thanh toán đúng bằng tổng đơn). Ở đây hệ thống không có đơn và không có thanh
  toán nào, nên không chứng minh được khách sai. Hai ref `found=false` là bằng chứng của sự vắng
  mặt, không phải bằng chứng phản bác. Confidence để thấp (0,3) vì đơn có thể nằm ở hệ thống khác
  hoặc khách gõ sai mã.

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_022`**: "Order e6b23db78d4473c921fb9315e04b5c0f arrived 11 days late. I want
compensation."

- order-agent: `get_order` (`ev_MOCK_wPMW7EfAi6qHXMUbt-D5EHW7S0-bycNQ`) và `get_order_items`
  (`ev_MOCK_FAg8-mN-7Z8zpDcEzvhfjRwsdaVA1jcn`). Đơn có 2 item của 2 seller, tổng phí ship
  32,65 BRL, `shipping_limit_date` muộn nhất là 2017-04-26 21:01:54.
- shipment-agent: `get_shipment` (`ev_MOCK_9TEqAkN2MQwcpTf6pBrMwdNAEWF29Nq_`). Bàn giao cho hãng
  vận chuyển lúc 2017-05-04 11:36:47; ngày hẹn giao 2017-05-12; shipment ghi giao 2017-05-18
  18:30:02, còn order ghi giao 2017-05-17 09:30:02. **Hai nguồn lệch nhau.**
- policy-agent: `get_policy("data_sources")` (`ev_MOCK_NSUldjLel_kjjtrmLkXMMpZhka02NiA8`): "Carrier
  tracking (shipment) is authoritative over the order record". Do đó chọn ngày của shipment và ghi
  `data_conflicts` = `delivery_date`, sources `[order, shipment]`, selected `shipment`,
  `CARRIER_TRACKING_AUTHORITATIVE`. Tiếp theo gọi `get_policy("late_delivery")`
  (`ev_MOCK_EAUJEH7ZtqrQwINeEuP50QbvQC2_cj6T`) để lấy luật bồi thường và luật trách nhiệm.
- Suy luận: giao ngày 18/05 so với hẹn 12/05 là trễ 6 ngày lịch (khách nói 11 ngày; số khách nói
  không được dùng). Bàn giao 04/05 muộn hơn hạn 26/04, nên theo policy lỗi thuộc **seller**.
- Kết luận: `late_delivery_seller`, `action_required`, confidence 0,85 (hạ từ 0,92 vì có xung đột
  nguồn), hoàn 32,65 BRL (toàn bộ phí ship, entity là order id), quy trách nhiệm cho cả 2 seller.
  Nếu dùng ngày của order (17/05) thì kết luận vẫn là trễ và lỗi seller: xung đột không đổi loại
  vấn đề, chỉ đổi số ngày trễ.

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_082`**: "Where is the refund for canceled order ec07c952b2e699cd885db38a3c9362f9?"

- Evidence: đơn `canceled`; payments có 2 capture: thẻ tín dụng 7,32 BRL và voucher 102,39 BRL,
  tổng 109,71 BRL đúng bằng tổng đơn, nên payment-agent báo `SPLIT_CAPTURES_MATCH_TOTAL`. Refund
  `rf_f18a5320bea10016` 109,71 BRL ở trạng thái `failed` (`issuer_declined`), nhưng gắn với
  payment reference của **capture thẻ 7,32 BRL**. Ref đã trích: refunds
  `ev_MOCK_vyfBmJzzOzPKiMKY5zkxCuj8Z2ORrnxi`, policy `refund_sla`
  `ev_MOCK_LP0TtNzwucqenuD54uh5KtbhzAsPjzMD`.
- Kết luận: `refund_failed`, hoàn lại 109,71 BRL theo `refund_id`, bên chịu trách nhiệm
  `payment_provider`, confidence 0,92.
- **Vì sao không chắc**: policy nói "re-issue the full refund amount", nên tôi hoàn 109,71 BRL.
  Nhưng 102,39 BRL trong số đó khách trả bằng voucher; hoàn toàn bộ về thẻ (vốn chỉ bị trừ 7,32
  BRL) có thể là hoàn sai kênh. Có lẽ đúng hơn là chia hai `refund_lines`: 7,32 BRL về thẻ, 102,39
  BRL trả lại voucher. Ngoài ra `affected_entities.payment_references` của tôi chỉ có capture thẻ
  (theo bản ghi refund), không có capture voucher. Confidence 0,92 có lẽ quá cao cho case này.
- **Sẽ sửa thế nào**: khi refund failed gắn với một đơn trả nhiều phần, refund-agent đối chiếu số
  tiền refund với từng capture; nếu số tiền refund lớn hơn capture được tham chiếu, tách
  `refund_lines` theo capture và hạ confidence xuống khoảng 0,7. Cùng loại không chắc chắn: tôi
  chọn `platform` là bên chịu trách nhiệm cho `canceled_order_paid` (10 case) và
  `unavailable_order_paid` (9 case) vì policy không nói ai chịu; scorer có thể muốn `seller`.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Refund, trừ trùng, thu thừa và xung đột nguồn là dữ liệu sinh "sạch": mỗi case đúng một vấn đề, số tiền khớp tới 0,01 BRL, và 100 case chia đều 9 case cho mỗi loại (`canceled_order_paid` 10). Luật so tổng capture với tổng đơn với sai số 0,01 BRL của tôi chạy đúng vì vậy. Với dữ liệu sàn thật (phí trả góp, hoàn một phần, làm tròn, nhiều vấn đề cùng lúc) thì luật này sẽ xếp nhầm nhiều đơn vào `payment_mismatch`. |
| Lời khiếu nại sinh từ mẫu câu | 100 lời khách chỉ thuộc 18 mẫu câu tiếng Anh, nên bộ regex `INTENT_RULES` phân loại được 100/100 câu. Kết quả này không nói gì về câu thật: câu tiếng Việt hay tiếng Bồ Đào Nha, câu diễn đạt lại, câu nêu hai vấn đề hay câu ghi sai mã đơn sẽ rơi về nhánh `UNKNOWN`/`GENERIC_PAYMENT` và có thể bị hỏi sai câu hỏi. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi `503` độc lập từng lời gọi và độ trễ gần 0. Với tối đa 3 lần thử, tỉ lệ request thành công là 418/420 = 99,52 % ở `fault=0.2` và 425/425 = 100 % ở `fault=0.05`. Sự cố thật thường kéo dài liền (một dịch vụ chết vài phút); khi đó cả 3 lần thử trong vòng vài giây đều có thể lỗi, nên không thể dùng kết quả 2/100 case hạ cấp này để dự báo mức hạ cấp khi dịch vụ mất kết nối kéo dài. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không xem được điểm từng case (scorer giữ đáp án riêng). Tín hiệu duy nhất là phân bố 9 case/loại và việc soát tay. Các lựa chọn không có trong policy (bên chịu trách nhiệm cho `canceled_order_paid`/`unavailable_order_paid`, mã `cause_code`, `resolution_actions`) có thể lệch đáp án dù `primary_issue` đúng. Điểm cao cũng chỉ có nghĩa là khớp đáp án của bộ case, không có nghĩa khách hàng hài lòng. |

## 5. Ghi nhận hỗ trợ

- **AI**: Claude Code (model Claude Opus 5.5) chạy trong editor, dùng cho: đọc repo và lập kế
  hoạch theo checkpoint; viết script thăm dò dữ liệu qua MCP (để ngoài repo); viết
  `src/student_agent/workflow.py` (coordinator, 5 agent, verifier); soạn dự đoán (công thức
  `F + F²` và `F³`) trước khi chạy; chạy thí nghiệm, `simulate`, `package`; soạn nháp
  `ARCHITECTURE.md` và báo cáo này. Tôi đã đọc lại và chịu trách nhiệm về toàn bộ code và số liệu.
- **Dữ liệu**: mạng nơi làm bài không truy cập được Kaggle (kết nối bị reset), nên 7 file CSV Olist
  được tải từ bản sao công khai trên Hugging Face (`aviahYadler/Olist_Ecommerce_Dataset`; hai bản
  sao khác cho kết quả giống hệt từng byte). `day24 build-world` xác nhận dữ liệu khớp mã băm của
  khoá học.
- **AI rà soát sau khi hoàn thành**: Codex kiểm tra test, lint, điều kiện nộp; sửa xuống dòng
  trong `workflow.py`, sửa cách diễn giải metric retry trong báo cáo, và chạy lại lượt `final`
  cùng lệnh đóng gói, xác minh bài nộp.
- **Tài liệu đã đọc**: `README.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, schema trong `contracts/`, mã `resilience.py`,
  `cli.py`, `fallback.py`, `verify.py`.
- **Người đã trao đổi**: không trao đổi bài với học viên khác.

## 6. Bonus (nếu làm)

Không làm bài nâng cao (MCP Apps, AG-UI).
