# Báo cáo Day 24 · Track 3 · Phạm Trung Kiên · 2A202603479

Fork: https://github.com/kienpham0607/K5-L3A-Track3-Day24-PhamTrungKien-2A202603479-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
