# Architecture Record · Day 24 · Track 3

Thiết kế của `solve_case` trong [src/student_agent/workflow.py](src/student_agent/workflow.py).
Tài liệu chỉ ghi quyết định kiểm chứng được (tool, điều kiện, mã quyết định trong trace); không có
prompt hay nội dung suy luận. Hệ thống chỉ dùng **luật**, không gọi LLM.

## 1. System overview

```text
inputs/<case_id>.json
      │  (CLI ghi case_received)
      ▼
Coordinator ── đọc lời khách bằng regex → intent (chỉ để chọn câu hỏi, không phải evidence)
      │
      ├─ task_assigned LOOKUP_ORDER ──────► Order agent ── get_order, get_order_items
      │                                         │ handoff ORDER_<STATUS> | ORDER_NOT_FOUND
      │  theo order_status + intent:
      ├─ canceled / unavailable ───────────► Payment agent (get_payments) + Refund agent (get_refunds)
      ├─ đã giao + intent giao hàng ───────► Shipment agent (get_shipment)
      ├─ đã giao + intent thanh toán ──────► Payment agent (get_payments)
      │                                         │ handoff <MÃ PHÁT HIỆN> + evidence_refs
      ├─ task_assigned LOOKUP_POLICY_* ────► Policy agent (get_policy: refund | late_delivery |
      │                                         refund_sla | payments | data_sources)
      │                                         │ policy_decided APPLY_<RULE>, handoff
      ▼
Coordinator áp luật → output nháp
      │  task_assigned VERIFY_DRAFT
      ▼
Verifier (không gọi tool) ── verification_completed PASS | DOWNGRADED_<lý do>
      │  (CLI ghi output, case_finalized)
      ▼
outputs/<case_id>.json, traces/trace.jsonl, results/runs.csv

Mọi lời gọi tool: agent → CaseContext.fetch → ResilientGateway.try_call (idempotency, retry,
timeout) → MCP Evidence Gateway (HTTP + Bearer MCP_API_KEY) → audit.
```

Luồng là tuần tự trong một case (không có vòng lặp, không gọi lại agent đã xong), các case chạy lần
lượt theo CLI.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (message, `referenced_order_ids`, `received_at`) | Đọc intent bằng regex; chọn agent theo `order_status` và intent; áp luật nghiệp vụ lấy từ policy; ghép output. Không gọi tool. | `task_assigned` cho từng agent; output nháp gửi verifier |
| Order/item | `order_id` | `get_order`, `get_order_items`: đơn có tồn tại không, trạng thái, item, seller, tổng `price + freight_value`, tổng phí ship, `shipping_limit_date` muộn nhất | `handoff ORDER_<STATUS>` hoặc `ORDER_NOT_FOUND` |
| Payment | `order_id`, tổng tiền đơn | `get_payments`: tổng đã capture, cặp capture trùng (`authorization_id` + số tiền), chênh lệch với tổng đơn | `DUPLICATE_CAPTURE_FOUND`, `CAPTURED_ABOVE_ORDER_TOTAL`, `SPLIT_CAPTURES_MATCH_TOTAL`, `SINGLE_CAPTURE_MATCHES_TOTAL`, `PAYMENTS_NOT_FOUND` |
| Shipment | `order_id`, bản ghi order, `shipping_limit_date` muộn nhất | `get_shipment`: trễ theo **ngày lịch** (`delivered_at` so với `estimated_delivery_date`), bàn giao trễ theo **ngày và giờ** (`handed_to_carrier_at` so với hạn muộn nhất), xung đột ngày giao order/shipment | `LATE_SELLER_HANDOVER`, `LATE_IN_TRANSIT`, `DELIVERED_ON_TIME`, `NOT_DELIVERED_YET`, `SHIPMENT_NOT_FOUND` |
| Refund | `order_id`, `received_at` | `get_refunds`: refund `failed`, `pending` còn hạn (`received_at <= expected_by`) hay quá hạn | `REFUND_FAILED`, `REFUND_PENDING_WITHIN_SLA`, `REFUND_PENDING_PAST_SLA`, `NO_REFUND_ISSUED` |
| Policy | `topic`, khoá luật cần có | `get_policy(topic)`; kiểm khoá luật (`duplicate_capture`, `overcharge`, `split_payment`, `compensation`, `delivery_date`, `failed_refund`, `pending_within_sla`, `canceled_or_unavailable_after_payment`) có trong policy | `policy_decided APPLY_<KHOÁ>`, `handoff POLICY_<TOPIC>_READY` |
| Verifier | output nháp + evidence đã nhận trong case | Kiểm các invariant ở mục 6. Không gọi tool. | `verification_completed PASS` hoặc `DOWNGRADED_<lý do>` |

Quyền gọi tool được **ép trong code**: `TOOL_OWNERS` trong `workflow.py` ánh xạ actor → tập tool;
`CaseContext.fetch` raise `PermissionError` nếu một agent gọi tool ngoài miền của mình. Coordinator
và verifier không có tool nào. Không agent nào gọi `get_seller`, `get_product`, `get_customer`
(seller id đã có trong item; customer và product không ảnh hưởng kết luận).

## 3. Giao tiếp giữa các agent

- **Envelope**: coordinator gọi agent như một hàm async với `order_id` (và dữ liệu cần thiết như
  tổng tiền đơn); agent trả một `dict` phát hiện (finding) gồm `evidence` (ref + data) và các số
  đã tính. Mọi thứ đi qua một `CaseContext` gắn với **một `case_id`**: `case_id` được truyền vào
  mọi `try_call`, idempotency key chứa `case_id`, và CLI gọi `gateway.forget_case` sau mỗi case,
  nên evidence không đi qua case khác.
- **Điều kiện handoff**: agent luôn kết thúc bằng một `handoff` về coordinator với mã phát hiện ở
  mục 2 và các `evidence_refs` nó đã dùng. Nếu nguồn của nó không phản hồi sau khi gateway hết
  retry, agent `handoff SOURCE_UNAVAILABLE_<TOOL>` (kèm `error_kind`) rồi dừng case (mục 5).
- **Chọn agent**: `order_status` quyết định nhánh chính (`canceled`/`unavailable` → payment +
  refund; đã giao → shipment hoặc payment theo intent). Intent chỉ chọn câu hỏi cần trả lời, kết
  luận luôn lấy từ evidence: khách nói "trừ hai lần" nhưng capture cộng lại đúng bằng tổng đơn thì
  vẫn là `valid_split_payment`.
- **Timeout và vòng lặp**: mỗi lời gọi có `call_timeout` 60 s, tối đa 3 lần thử
  (`RetryPolicy`); luồng trong một case là một chuỗi cố định tối đa 5 agent, không agent nào được
  gọi lại, nên không thể lặp vô hạn.
- **Trace**: chỉ ghi sự kiện quan sát được (`task_assigned`, `tool_result_consumed`, `handoff`,
  `policy_decided`, `verification_completed`) với `decision_code`, `tool_name`, `evidence_refs`;
  không ghi lời khách, prompt hay suy luận.

## 4. Evidence lifecycle

1. `CaseContext.fetch` gọi `gateway.try_call(tool, case_id=..., ...)`. Gateway (`mcp_gateway.py`)
   đã kiểm envelope `day24-mcp-evidence-v1` theo schema; response sai contract thành
   `invalid_response` và không được dùng.
2. Evidence nhận được lưu vào `CaseContext.received[evidence_ref]` (chỉ của case hiện tại) và ngay
   lúc đó agent emit `tool_result_consumed` với `tool_name` và ref.
3. Kết luận chỉ trích các ref **hỗ trợ trực tiếp** loại vấn đề, theo bảng evidence của GUIDE:
   `duplicate_charge` → payments + policy `payments`; `payment_mismatch`/`valid_split_payment` →
   payments + items + policy; `canceled_order_paid` → order + payments + policy `refund`;
   `unavailable_order_paid` → order + items (`items: []` cũng là evidence) + payments + policy;
   `late_delivery_*`/`unsupported_claim` (giao hàng) → order + items + shipment + policy
   `late_delivery` (+ `data_sources` khi có xung đột); `refund_pending`/`refund_failed` → refunds +
   policy `refund_sla`; `insufficient_evidence` → order `found=false` (+ payments `found=false` khi
   khách nói về tiền).
4. Entity `found=false` là **bằng chứng của sự vắng mặt** và được trích như mọi evidence khác.
5. `affected_entities` chỉ lấy id xuất hiện trong evidence đã nhận; không tạo, sửa hay chép ref
   giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 (server trả `503 service unavailable, try again`, khớp marker `503`, `unavailable`, `try again` trong `TRANSIENT_MARKERS`) | Có: tối đa 3 lần thử, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Agent dùng `try_call`; hết lượt thử thì case thành `insufficient_evidence` / `needs_investigation`, confidence 0,2, cause `SOURCE_UNAVAILABLE_<TOOL>`, chỉ trích ref đã thật sự nhận; in `DEGRADED <case>` ra stderr | `handoff SOURCE_UNAVAILABLE_<TOOL>` (attribute `error_kind=transient`), rồi `verification_completed` |
| Not found | Không: cache âm theo idempotency key | Server trả evidence `found=false` (không phải lỗi): dùng làm bằng chứng vắng mặt → `insufficient_evidence`, cause `ORDER_NOT_FOUND`. Nếu là lỗi not-found thật: như dòng trên | `handoff ORDER_NOT_FOUND` / `PAYMENTS_NOT_FOUND` |
| Response sai evidence contract | Không | Như dòng timeout: không dùng dữ liệu đó, hạ cấp case | `handoff SOURCE_UNAVAILABLE_<TOOL>` (`error_kind=invalid_response`) |
| Gọi ngoài phạm vi case (`... outside the scope of case ...`) | Không (`invalid_request`) | Hạ cấp case như trên; không thử id khác. Order id lấy từ `referenced_order_ids`, chỉ dùng regex trên lời khách khi field này rỗng | `handoff SOURCE_UNAVAILABLE_<TOOL>` (`error_kind=invalid_request`) |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: hệ thống không gọi LLM | Intent đọc bằng luật regex (`INTENT_RULES`) | Không có |
| Source conflict (ngày giao trên order khác ngày giao trên shipment) | Không | Policy agent gọi `get_policy("data_sources")`; dùng nguồn policy chỉ định (`shipment`, "carrier tracking is authoritative"), ghi `data_conflicts` (`field=delivery_date`, `sources=[order, shipment]`, `selected_source=shipment`, `resolution_code=CARRIER_TRACKING_AUTHORITATIVE`), hạ confidence từ 0,92 xuống 0,85 | `policy_decided APPLY_DELIVERY_DATE` |
| Invalid specialist result (policy thiếu khoá luật cần áp, verifier phát hiện vi phạm) | Không | Policy thiếu khoá → hạ cấp như lỗi nguồn (`rule_missing`). Verifier fail → giữ ref đã trích, `case_status=needs_investigation`, confidence ≤ 0,2, bỏ tiền hoàn, action `ESCALATE_TO_MANUAL_REVIEW` | `handoff POLICY_RULE_MISSING_<KHOÁ>`; `verification_completed DOWNGRADED_<lý do>` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`). Nhánh hạ cấp được kiểm
thêm bằng một nguồn giả luôn trả `503` cho `get_order`, `get_payments`, `get_shipment`,
`get_policy`: cả 4 output đều đúng schema, `needs_investigation`, verifier PASS.

Retry có giới hạn và idempotent. Không chuyển missing evidence thành dữ liệu phỏng đoán.

## 6. Verification invariants

Verifier chạy trước khi trả output, không gọi tool, chỉ đối chiếu với evidence đã nhận trong case:

1. **Money totals**: tổng `refund_lines[].amount_brl` bằng `recommended_refund_brl` (làm tròn 2 chữ số).
2. **Status/refund/action**: `no_action` thì không có tiền hoàn; `action_required` thì phải có ít
   nhất một `resolution_actions`.
3. **Evidence ownership**: mọi `evidence_ref` trong output nằm trong `CaseContext.received` của
   **chính case này** (ref thật do server cấp cho key của mình trong lần chạy này).
4. **Claim linkage**: kết luận khác `needs_investigation` phải có ít nhất một evidence.
5. **Entity scope**: mọi id trong `affected_entities` và mọi `refund_lines[].entity_id` xuất hiện
   trong dữ liệu evidence đã nhận.
6. **Responsibility**: `late_delivery_seller` phải quy trách nhiệm cho seller có id nằm trong
   `seller_ids`.
7. **Confidence bounds**: `confidence` trong [0, 1]; `insufficient_evidence` phải có confidence
   ≤ 0,5 và không hoàn tiền.

Schema output do CLI kiểm (`contracts.validate_output`) trước khi ghi file. Khi một invariant
fail, verifier **hạ cấp** (mục 5) thay vì sửa cho đẹp. Ở lần chạy `final`, cả 100 case đều PASS.

## 7. Reproducibility

- Python 3.12.10 (dự án yêu cầu ≥ 3.11), cài bằng `pip install -e ".[dev]"`; phiên bản thư viện
  được giới hạn trong `pyproject.toml` (`mcp>=2,<3`, `httpx2>=2,<3`, `jsonschema>=4.25,<5`,
  `python-dotenv>=1.1,<2`).
- Không dùng LLM, không có random trong `workflow.py`: cùng dữ liệu cho cùng kết luận. Nguồn ngẫu
  nhiên duy nhất là lỗi tiêm của server (`--fault-rate`) và jitter của retry.
- Concurrency: các case chạy tuần tự, trong một case các agent chạy tuần tự (không gọi song song).
  Với server không lỗi: 425 request MCP cho 100 case (`results/runs.csv`, dòng `final`).
- Dữ liệu: `world.json` dựng bằng `day24 build-world` và khớp mã băm của khoá học
  (`OK: ... matches the course data`).
- Lệnh: `day24 mock-server` (terminal riêng) → `day24 run --note "<điều kiện>"` →
  `day24 validate` → `day24 package` → `day24 verify --mssv <MSSV>`. Trên máy có chính sách chặn
  file `.exe`, dùng `python -m student_agent.cli <lệnh>` thay cho `day24`.
- Không ghi API key ở đây; `MCP_API_KEY` chỉ nằm trong `.env` (không commit).
