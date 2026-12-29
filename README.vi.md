# AutoFormCLI & Web Dashboard

Công cụ tự động nhận diện và điền biểu mẫu web (HTML thường, React/Vue, Google Forms, và các form dùng ARIA) từ dữ liệu `.csv` / `.json` / `.xlsx`, có giãn cách thời gian ngẫu nhiên giữa các lần gửi, lưu trạng thái để dừng và tiếp tục được.

Hỗ trợ đầy đủ cả **Giao diện Web Dashboard trực quan** (`mo_dashboard.bat` — khuyên dùng) lẫn **dòng lệnh CLI / menu `chay.bat`**.

Chạy hoàn toàn trên máy bạn, **không cần Claude hay bất kỳ dịch vụ AI nào** (trừ cờ `--llm` tùy chọn của lệnh `map`).

> **Chỉ dùng với form của chính bạn hoặc form bạn được phép gửi dữ liệu.** Gửi hàng loạt vào form của người khác có thể vi phạm điều khoản dịch vụ hoặc pháp luật. Tool không vượt CAPTCHA.

---

## Mục lục

1. [Cài đặt](#1-cài-đặt)
2. [Bắt đầu nhanh](#2-bắt-đầu-nhanh)
3. [Hướng dẫn chi tiết Web Dashboard](#3-hướng-dẫn-chi-tiết-web-dashboard)
4. [Quy trình chi tiết trên CLI](#4-quy-trình-chi-tiết-trên-cli)
5. [Chuẩn bị dữ liệu](#5-chuẩn-bị-dữ-liệu)
6. [Tham chiếu lệnh và cờ (CLI)](#6-tham-chiếu-lệnh-và-cờ-cli)
7. [Thiết lập thời gian điền và giãn cách](#7-thiết-lập-thời-gian-điền-và-giãn-cách)
8. [Trạng thái, dừng và tiếp tục](#8-trạng-thái-dừng-và-tiếp-tục)
9. [Chạy theo lịch](#9-chạy-theo-lịch)
10. [Xử lý sự cố](#10-xử-lý-sự-cố)
11. [Giới hạn đã biết](#11-giới-hạn-đã-biết)
12. [Cấu trúc dự án](#12-cấu-trúc-dự-án)
13. [Cách tool hoạt động bên trong](#13-cách-tool-hoạt-động-bên-trong)

---

## 1. Cài đặt

Yêu cầu: Windows/macOS/Linux, **Python 3.10 trở lên**.

```cmd
cd /d D:\form
pip install -r requirements.txt
pip install -r requirements_web.txt
python -m playwright install chromium
```

Kiểm tra:

```cmd
python main.py --help
```

> Lưu ý: Nếu bạn mở bằng **`mo_dashboard.bat`**, script sẽ tự kiểm tra và cài `requirements_web.txt` (`fastapi`, `uvicorn`, `python-multipart`) nếu máy chưa có.

Gợi ý: nếu máy có các gói Python khác dễ xung đột phiên bản (ví dụ `lseg-data` cần `httpx<0.28`), hãy dùng môi trường riêng:

```cmd
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install -r requirements_web.txt
python -m playwright install chromium
```

Thư viện tùy chọn `anthropic` (`pip install anthropic`) chỉ cần nếu dùng `--llm`.

---

## 2. Bắt đầu nhanh

### Cách 1: Dùng Web Dashboard (Khuyên dùng)

Mở thư mục `D:\form`, bấm đúp **`mo_dashboard.bat`** (hoặc chạy `python web_app.py`).
Trình duyệt sẽ tự mở tại **`http://127.0.0.1:8000`** với 4 bước trực quan:

1. **Form & Dữ liệu** — Dán link form để quét, kéo-thả tải file `.csv`/`.xlsx`/`.json` và xem trước.
2. **Ghép cột trực quan** — Chọn cột bằng dropdown, kiểm tra dữ liệu và **sửa nhanh ô bị lỗi trực tiếp trên web**.
3. **Cấu hình & Chạy** — Chọn giãn cách, khung giờ, xem thời gian dự kiến, bấm **Chạy THỬ (Dry-run)** rồi **Chạy THẬT**.
4. **Giám sát & Kết quả** — Xem tiến độ + đếm ngược trực tiếp, nút **Dừng an toàn**, xem ảnh chụp màn hình ngay trên web và chạy lại dòng lỗi.

> Giữ cửa sổ đen của `mo_dashboard.bat` mở trong suốt quá trình sử dụng. Khi xong việc, đóng cửa sổ hoặc nhấn `Ctrl+C` để tắt server.

### Cách 2: Bấm đúp `chay.bat` (Menu dòng lệnh)

Mở thư mục `D:\form`, bấm đúp **`chay.bat`**. Menu có sẵn:

| Mục | Làm gì |
|---|---|
| 1 | Quét form mới (dán link, link `/edit` tự đổi thành `/viewform`) |
| 2 | Ghép cột dữ liệu với câu hỏi |
| 3 | Chạy thử (dry-run), không gửi |
| 4 | Chạy thật |
| 5 | Xem trạng thái các dòng |
| 6 | Chạy lại các dòng thất bại |
| 7 | Đổi file schema / file dữ liệu |

### Cách 3: Gõ lệnh CLI trực tiếp

```cmd
python main.py scan --url "https://docs.google.com/forms/d/<ID>/viewform" --out schemas\schema.json
python main.py map  --schema schemas\schema.json --data data\data.csv
python main.py run  --schema schemas\schema.json --data data\data.csv --dry-run --limit 1 --headless
python main.py run  --schema schemas\schema.json --data data\data.csv --delay-min 45 --delay-max 180 --headless
```

---

## 3. Hướng dẫn chi tiết Web Dashboard

### Khởi động, thanh ngữ cảnh & bảng "Các dự án đang chạy & theo dõi"

- Bấm đúp **`mo_dashboard.bat`** để mở Dashboard tại `http://127.0.0.1:8000`.
- Trên **thanh trên cùng** luôn hiển thị 3 mục chọn nhanh cặp làm việc hiện tại:
  - **Form (Schema):** danh sách các form đã quét trong `schemas\`.
  - **Dữ liệu:** danh sách file trong `data\`.
  - **Sheet:** tự xuất hiện khi file dữ liệu là Excel (`.xlsx`/`.xlsm`).
- **Chỉ báo trạng thái** góc phải (`Sẵn sàng` / `Dry-run X/Y` / `Đang chạy X/Y`) luôn cập nhật trực tiếp; bấm vào để chuyển nhanh sang tab Giám sát.
- Nếu bạn vừa chép file thủ công vào `data\` hoặc `schemas\`, bấm nút **Làm mới** để cập nhật danh sách.
- **Bảng "Các dự án đang chạy & theo dõi"** nằm ngay phía trên màn hình chính (có thể lọc theo trạng thái hoặc bấm **Thu gọn** khi cần):
  - Hiển thị tất cả các form hiện có kèm trạng thái (`● ĐANG CHẠY`, `● Đang chạy dở`, `⚠ Có lỗi`, `✓ Hoàn tất`, `Chưa chạy`), thanh tiến độ mini và tệp dữ liệu đang gắn.
  - **Bấm trực tiếp vào thẻ dự án** (hoặc nút **Xem tiến độ**) để tự động chọn đúng form + dữ liệu và mở thẳng sang **Tab 4 (Giám sát & Kết quả)**.
  - Bấm **Cấu hình / Chạy** để nhảy thẳng sang **Tab 3** chạy tiếp.
  - Bấm **Mở form ↗** (có trên từng thẻ dự án, danh sách schema và Tab 4 Giám sát) để mở trực tiếp trang biểu mẫu gốc trên tab trình duyệt mới.
  - Bấm **Xóa** (có hộp thoại xác nhận) để xóa dự án khỏi Dashboard và bộ nhớ lưu trữ (`schemas\*.json` + `state\*.json`); tệp dữ liệu trong `data\` vẫn được giữ nguyên.

> **Tùy biến cổng / trình duyệt (nâng cao):** Nếu cổng `8000` đang bị chương trình khác chiếm, mở PowerShell trong `D:\form` và chạy:
> ```powershell
> $env:AUTOFORM_PORT="8080"; python web_app.py
> ```
> Thêm `$env:AUTOFORM_NO_BROWSER="1"` nếu không muốn tự mở trình duyệt.

### Bước 1 — Tab `1. Form & Dữ liệu`

1. **Quét biểu mẫu mới:**
   - Dán đường dẫn form vào ô **Đường dẫn (URL) biểu mẫu** (link Google Form dạng `/edit` tự động đổi thành `/viewform`).
   - Đặt **Tên file schema** (ví dụ `khao_sat_q4`, tự thêm `.json` trong `schemas\`). Nếu để trống, tool tự tạo tên theo thời gian.
   - Bật **Hiện cửa sổ trình duyệt khi quét** nếu muốn quan sát trực tiếp hoặc form tải chậm cần tăng **Chờ trang render (ms)** (ví dụ `3000–4000`).
   - Bấm **Quét form ngay**. Quét xong, Dashboard tự chọn schema mới và chuyển sang Bước 2.
2. **Tải lên & chọn tệp dữ liệu:**
   - Kéo-thả file `.csv`, `.xlsx`, `.json` vào vùng tải lên (hoặc bấm để chọn file).
   - Mặc định **không ghi đè** file trùng tên (sẽ tạo bản mới có hậu tố `_2`). Chỉ tick **Ghi đè nếu trùng tên** khi bạn chắc chắn muốn thay file cũ.
   - Dưới mục **Xem trước dữ liệu đang chọn**, bạn có thể kiểm tra 25 dòng đầu và bấm nút **Sửa** ở bất kỳ dòng nào nếu muốn chỉnh nhanh trước khi ghép cột.

### Bước 2 — Tab `2. Ghép cột trực quan` & Sửa nhanh dữ liệu lỗi

1. **Ghép cột dữ liệu với câu hỏi:**
   - Khi mở lần đầu cho schema chưa ghép, hệ thống tự động ghép thử bằng thuật toán so khớp mờ + từ đồng nghĩa Việt-Anh.
   - Trên từng câu hỏi, mở dropdown ở cột **Cột dữ liệu hoặc hằng số**:
     - Chọn tên cột trong file dữ liệu; hoặc
     - Chọn **`= Nhập giá trị cố định (hằng số)`** và gõ giá trị cố định áp dụng cho mọi dòng; hoặc
     - Chọn **`-- Không ghép --`** để bỏ qua (nếu câu hỏi không bắt buộc).
   - Ý nghĩa nhãn màu trạng thái:
     - **Xanh lá:** điểm khớp cao (≥ 80) hoặc đã chỉnh thủ công.
     - **Xanh dương:** đang dùng hằng số cố định.
     - **Vàng:** khớp điểm thấp, nên đối chiếu lại ở cột **Mẫu (dòng 1)**.
     - **Đỏ (`Thiếu bắt buộc`):** câu hỏi bắt buộc nhưng chưa ghép dữ liệu.
   - Bấm **Tự ghép lại** nếu muốn tính lại theo **Ngưỡng tự ghép** mới, sau đó bấm **Lưu ánh xạ** để ghi vào file `schemas\*.json`.
2. **Kiểm tra & Sửa nhanh ô dữ liệu bị lỗi trực tiếp trên web:**
   - Bấm **Kiểm tra dữ liệu** — bảng **Kết quả kiểm tra dữ liệu** ở dưới sẽ liệt kê chi tiết từng **LỖI** (đỏ, bắt buộc sửa) và **CẢNH BÁO** (vàng) kèm đúng số dòng và tên cột.
   - Ngay tại cột **Sửa nhanh trực tiếp** của từng dòng lỗi:
     - Gõ giá trị đúng vào ô nhập (với trường chọn radio/dropdown/select, bấm vào ô sẽ xổ **gợi ý sẵn các lựa chọn hợp lệ của form**).
     - Bấm **Lưu ô** (hoặc nhấn phím **`Enter`**). Dữ liệu được ghi an toàn thẳng vào file gốc (`.csv`, `.xlsx` hoặc `.json`) và hệ thống **tự động kiểm tra lại ngay lập tức** để xác nhận lỗi đã hết.
     - Nếu cần sửa nhiều cột cùng lúc trên dòng đó, bấm nút **Cả dòng** để mở hộp thoại sửa toàn bộ các cột.
   - Lưu ý: Với file Excel `.xlsx`, hãy **đóng file trong Microsoft Excel** trước khi lưu từ web để tránh Windows khóa quyền ghi file.

### Bước 3 — Tab `3. Cấu hình & Chạy`

1. **Thiết lập giãn cách & phạm vi:**
   - **Chế độ giãn cách:** `Ngẫu nhiên chuẩn (jitter)` (khuyên dùng), `Cố định (fixed)`, hoặc `Theo khung giờ (window + jitter)`.
   - **Khung giờ hoạt động:** nhập dạng `HH:MM-HH:MM` (ví dụ `08:00-22:00`, hỗ trợ qua đêm như `22:00-06:00`).
   - **Bắt đầu từ dòng dữ liệu số / Giới hạn số dòng chạy:** dùng để chia lô (ví dụ mỗi ngày chỉ chạy `50` dòng).
   - **Tùy chọn nâng cao:** chỉnh độ trễ gõ phím (`ms/ký tự`), số lần retry lỗi mạng, hoặc đổi sang Google Chrome cài sẵn trên máy.
2. **Xem Dự toán & Chạy thử trước khi gửi thật:**
   - Khung **Dự toán & Khởi chạy** bên phải tự tính số dòng chưa chạy, trạng thái trước đó và **Thời gian dự kiến hoàn thành**.
   - Bấm **Chạy THỬ (Dry-run — không bấm Gửi)** trước (mặc định chạy 1 dòng nếu bạn để trống ô giới hạn). Tool tự chuyển sang Bước 4 và chụp ảnh trang cuối để bạn kiểm tra.
   - Khi ảnh dry-run đã chuẩn, quay lại Bước 3 bấm **Chạy THẬT (Gửi biểu mẫu)** → kiểm tra kỹ hộp thoại xác nhận → bấm **Xác nhận bắt đầu gửi thật**.

### Bước 4 — Tab `4. Giám sát & Kết quả`

- **Theo dõi trực tiếp:** xem tiến độ, tỷ lệ thành công/thất bại, pha hiện tại, **đồng hồ đếm ngược** tới lượt kế tiếp và nhật ký chạy thời gian thực.
- **Dừng an toàn & Tiếp tục chạy:** bấm nút đỏ **Dừng an toàn** bất cứ lúc nào. Sau khi dừng, chính nút đó sẽ đổi thành nút xanh **▶ Tiếp tục chạy** (và trên thẻ dự án cũng hiện nút **▶ Tiếp tục**). Bấm vào để chạy tiếp ngay từ dòng chưa xong với đúng cấu hình phiên trước (giữ nối tiếp nhật ký và không gửi trùng các dòng đã xong).
- **Xem ảnh chụp trực tiếp:** mọi ảnh dry-run và ảnh chụp lỗi trong `screenshots\` hiển thị ngay trên web — bấm vào ảnh hoặc nút **Xem ảnh** để phóng to kiểm tra.
- **Sửa dòng lỗi & chạy lại:**
  - Dùng bộ lọc chọn **Thất bại (FAILED)** để xem nguyên nhân lỗi và ảnh chụp của từng dòng.
  - Bấm **Sửa dòng** để sửa lại dữ liệu bị sai ngay trên web. Nhờ cơ chế so sánh mã băm dòng (`row_hash`), dòng vừa sửa sẽ tự động chuyển về **`PENDING`** (dữ liệu mới) để bạn chạy tiếp mà không gửi trùng các dòng đã `SUCCESS`.
  - Hoặc bấm **Chạy lại dòng FAILED** để bật nhanh tùy chọn chạy lại các dòng lỗi (nhớ kiểm tra tab Phản hồi của form trước đối với lỗi *"đã bấm Submit nhưng không xác nhận được"*).
  - Nút **Reset trạng thái** xóa sạch lịch sử chạy của schema hiện tại (chỉ dùng khi muốn chạy lại từ đầu toàn bộ danh sách).

---

## 4. Quy trình chi tiết trên CLI

### Bước 1. Quét form (`scan`)

```cmd
python main.py scan --url "<URL>" --out schemas\schema.json
```

- **Với Google Forms phải dùng link người trả lời (`/viewform`), không dùng `/edit`.** Link `/edit` là trang chỉnh sửa của chủ form, không có các ô nhập để điền.
- Tool mở trang, đợi mạng ổn định, quét toàn bộ DOM (kể cả iframe) và in bảng các trường: khóa (`key`), loại, nhãn, bắt buộc (`*`), danh sách tùy chọn.
- Kết quả lưu vào file schema (ví dụ `schemas\schema.json`).
- **Form nhiều trang:** lệnh `scan` chỉ thấy các trường của trang đang hiển thị (trang đầu). Các trường ở trang sau được nhận diện lúc chạy `run`. Xem [mục 13](#13-cách-tool-hoạt-động-bên-trong).

Cần kiểm tra: số trường có đủ không, loại có đúng không (radio, dropdown, ngày...), và nút điều hướng ("Tiếp", "Gửi") có được nhận ra không.

### Bước 2. Ghép dữ liệu (`map`)

```cmd
python main.py map --schema schemas\schema.json --data data\data.csv
```

Tool tự ghép cột dữ liệu với câu hỏi bằng so khớp mờ (rapidfuzz) kết hợp bảng từ đồng nghĩa Việt-Anh, nên "SĐT" khớp "Số điện thoại", "Email liên hệ" khớp "Email". Với trường có danh sách lựa chọn, tool còn đối chiếu giá trị mẫu của cột với các lựa chọn để tăng điểm.

Bảng ghép dùng màu:

- **Xanh:** điểm cao (từ 80) hoặc bạn đã sửa tay.
- **Vàng:** đã ghép nhưng điểm thấp, nên kiểm tra lại.
- **Đỏ:** trường bắt buộc chưa có dữ liệu.
- **Xám:** trường không bắt buộc, chưa ghép.

Các lệnh trong màn hình ghép:

| Gõ | Tác dụng |
|---|---|
| `<số>` | Sửa trường thứ N. Sau đó gõ số cột, hoặc `0` để bỏ ghép, hoặc `=giá trị` để dùng hằng số |
| `a` | Tự ghép lại từ đầu |
| `l` | Nhờ LLM ghép phần còn thiếu (cần chạy với `--llm`) |
| `v` | Kiểm tra dữ liệu (email sai, số điện thoại sai, giá trị không khớp lựa chọn...) |
| `s` | Lưu và thoát |
| `q` | Thoát, không lưu |

Mẹo: đặt hằng số `=Nam` cho một trường thì **mọi dòng** đều điền "Nam" cho trường đó, hữu ích với trường không có trong file dữ liệu.

Kết quả ghép được ghi ngược vào file schema. Thêm `--yes` để nhận ngay kết quả tự ghép, không hỏi.

### Bước 3. Chạy thử (`--dry-run`)

```cmd
python main.py run --schema schemas\schema.json --data data\data.csv --dry-run --limit 1 --headless
```

- Điền toàn bộ form qua các trang nhưng **không bấm "Gửi"**.
- Chụp ảnh trang cuối vào `screenshots\dryrun_<thời gian>.png`. **Hãy mở ảnh này kiểm tra** trước khi chạy thật.
- Không ghi file trạng thái; thời gian nghỉ giữa các dòng tối đa 3 giây.
- Bỏ `--headless` nếu muốn tự xem trình duyệt đang điền.

### Bước 4. Chạy thật

```cmd
python main.py run --schema schemas\schema.json --data data\data.csv --delay-min 45 --delay-max 180 --headless
```

- Tool hiển thị thông tin và hỏi "Bắt đầu gửi thật?" (gõ `y`). Thêm `--yes` để bỏ bước hỏi.
- Dashboard trực tiếp: tiến độ, số thành công và thất bại, tỷ lệ, đếm ngược đến lượt tiếp theo, thời gian ước tính, nhật ký.
- Mỗi dòng dữ liệu = một lần gửi, dùng một phiên trình duyệt sạch.
- Một dòng thường mất 20–35 giây (gõ từng ký tự, đi qua nhiều trang) cộng thời gian nghỉ.

### Bước 5. Kiểm tra kết quả

```cmd
python status.py state\schema.json
```

Hoặc mục 5 trong `chay.bat`. Sau đó **mở tab "Phản hồi" của form** để đối chiếu số lượng và nội dung. Tool xác nhận "thành công" dựa trên việc trang chuyển sang màn hình cảm ơn, không đọc lại dữ liệu từ phía form.

---

## 5. Chuẩn bị dữ liệu

### Quy ước thư mục

| Thư mục | Dùng để | Ai tạo |
|---|---|---|
| `data\` | Bỏ các bộ dữ liệu của bạn vào đây (`.csv`, `.xlsx`, `.json`) | Bạn |
| `schemas\` | Mỗi form một file schema (quét và ghép xong) | Tool |
| `state\` | Mỗi schema một file trạng thái cùng tên (`schemas\a.json` thì `state\a.json`) | Tool |
| `screenshots\` | Ảnh chụp lỗi và dry-run | Tool |

Cách làm việc với nhiều form/bộ dữ liệu: đặt tên schema theo tên form (ví dụ `schemas\khao_sat_q4.json`) và bỏ dữ liệu tương ứng vào `data\khao_sat_q4.csv`. Trong `chay.bat` mục 7 chỉ cần gõ tên file, không cần gõ thư mục.

### Định dạng file

| Loại | Ghi chú |
|---|---|
| `.csv` | Dòng đầu là tên cột. Tự thử các bảng mã UTF-8, UTF-16, cp1258, cp1252. Tự nhận dấu phân cách (`,` hoặc `;`) |
| `.xlsx` | Đọc sheet đầu; chọn sheet khác bằng `--sheet "Tên sheet"` |
| `.json` | Danh sách bản ghi `[{...}, ...]`, hoặc object chứa khóa `data`/`rows`/`records`/`items` |

Dòng trống hoàn toàn và cột rác `Unnamed: n` bị bỏ qua. Cột bắt đầu bằng `_autoform` bị bỏ qua. Tên cột không được trùng nhau.

### Quy ước giá trị theo loại trường

| Loại trường | Giá trị trong file | Ví dụ |
|---|---|---|
| Văn bản, email, số điện thoại | Nguyên văn | `an@example.com` |
| Radio, dropdown, select | Chữ của một lựa chọn (khớp mờ, không phân biệt hoa thường và dấu) | `Nam`, `Kỹ thuật / IT` |
| Nhiều lựa chọn (checkbox) | Các lựa chọn cách nhau bằng `;` hoặc `\|` hoặc xuống dòng | `Python;Docker;Git / GitHub` |
| Checkbox đơn | `1`, `true`, `yes`, `x`, `on`, `có`, `đồng ý` là chọn; giá trị khác là bỏ chọn | `có` |
| Thang điểm (1–5) | Số | `5` |
| Ngày | `2026-01-15` hoặc `15/01/2026` (ưu tiên ngày trước tháng) | `2026-01-15` |
| Tải file lên | Đường dẫn file tồn tại | `D:\anh\cv.pdf` |

Lưu ý:

- Dùng dấu phẩy `,` làm phân cách trong ô nhiều lựa chọn có thể gây nhầm khi lựa chọn có dấu phẩy; ưu tiên `;`.
- Ô trống: nếu trường **bắt buộc** thì dòng đó bị báo lỗi; nếu không bắt buộc thì bỏ qua trường đó.
- Dùng `--sheet` chỉ với `.xlsx`.

---

## 6. Tham chiếu lệnh và cờ (CLI)

### `scan`

| Cờ | Mặc định | Ý nghĩa |
|---|---|---|
| `--url` | (bắt buộc) | URL form (`http`, `https`, hoặc `file://` để thử) |
| `--out` | `schemas\form_schema.json` | File schema xuất ra |
| `--headless/--headed` | `--headless` | Ẩn hoặc hiện trình duyệt |
| `--settle-ms` | `1500` | Chờ thêm cho form SPA render (ms) |
| `--channel` | (không) | `chrome` để dùng Google Chrome cài sẵn |

### `map`

| Cờ | Mặc định | Ý nghĩa |
|---|---|---|
| `--schema` | (bắt buộc) | File schema |
| `--data` | (bắt buộc) | File dữ liệu |
| `--sheet` | (không) | Tên sheet Excel |
| `--threshold` | `60` | Điểm tối thiểu (0–100) để tự ghép |
| `--yes` | tắt | Không hỏi, nhận kết quả tự ghép |
| `--llm` | tắt | Dùng Claude ghép trường còn thiếu (cần `ANTHROPIC_API_KEY` và `pip install anthropic`). Mặc định chỉ gửi tên cột, không gửi dữ liệu thật |

### `run`

| Cờ | Mặc định | Ý nghĩa |
|---|---|---|
| `--schema`, `--data` | (bắt buộc) | File schema và dữ liệu |
| `--sheet` | (không) | Tên sheet Excel |
| `--mode` | `jitter` | `fixed`, `jitter` hoặc `window` |
| `--delay` | `60` | Giây nghỉ cố định (mode `fixed`) |
| `--delay-min`, `--delay-max` | `45`, `180` | Khoảng nghỉ ngẫu nhiên (giây) |
| `--window` | (không) | Khung giờ chạy, ví dụ `08:00-22:00` (bắt buộc với `--mode window`) |
| `--headless/--headed` | `--headed` | **Mặc định hiện cửa sổ trình duyệt**; thêm `--headless` để chạy ẩn |
| `--dry-run` | tắt | Điền thử, không bấm Gửi |
| `--state` | `state\state.json` | File lưu trạng thái |
| `--retries` | `3` | Số lần thử lại khi lỗi mạng hoặc timeout |
| `--retry-failed` | tắt | Chạy lại cả các dòng FAILED |
| `--start-row` | `1` | Bắt đầu từ dòng dữ liệu số N (dòng 1 là dòng dữ liệu đầu, không tính tiêu đề) |
| `--limit` | (không) | Chỉ chạy tối đa N dòng |
| `--reset` | tắt | Xóa trạng thái cũ, chạy lại từ đầu |
| `--type-delay-min`, `--type-delay-max` | `20`, `80` | Độ trễ giữa các phím gõ (ms) |
| `--channel` | (không) | `chrome` |
| `--force` | tắt | Chạy dù dữ liệu còn lỗi kiểm tra |
| `--yes`, `-y` | tắt | Bỏ qua câu hỏi xác nhận |

Trước khi chạy, tool kiểm tra dữ liệu theo ánh xạ. Nếu có **lỗi** (ví dụ trường bắt buộc không có dữ liệu) thì dừng, trừ khi dùng `--force`. **Cảnh báo** (ví dụ email nghi ngờ sai) chỉ hiển thị, không chặn.

### Mã thoát của `run`

| Mã | Ý nghĩa |
|---|---|
| `0` | Thành công (hoặc không còn dòng nào cần chạy) |
| `1` | Lỗi đầu vào (file không có, schema chưa ghép, dữ liệu lỗi) |
| `2` | Chạy xong nhưng có dòng thất bại |
| `130` | Bị dừng bằng Ctrl+C |

---

## 7. Thiết lập thời gian điền và giãn cách

Thời gian trong tool có **3 tầng** độc lập:

| Tầng | Là gì | Chỉnh bằng |
|---|---|---|
| A. Giãn cách giữa 2 lần gửi (2 dòng dữ liệu) | Khoảng nghỉ giữa form này và form kế tiếp | `--mode`, `--delay`, `--delay-min`, `--delay-max`, `--window` |
| B. Tốc độ điền trong một lần gửi | Gõ nhanh hay chậm, nghỉ giữa các ô | `--type-delay-min`, `--type-delay-max` (và hằng số trong code) |
| C. Thời gian chờ tối đa | Chờ trang tải, chờ xác nhận gửi, chờ giữa các lần thử lại | `--retries` (và hằng số trong code) |

### A. Giãn cách giữa các lần gửi

| Chế độ | Cờ | Hành vi |
|---|---|---|
| `fixed` | `--mode fixed --delay 60` | Nghỉ đúng 60 giây giữa mọi lần gửi |
| `jitter` (mặc định, khuyên dùng) | `--delay-min 45 --delay-max 180` | Nghỉ ngẫu nhiên trong khoảng, theo phân phối chuẩn |
| `window` | `--mode window --window 08:00-22:00` | Như `jitter` nhưng chỉ chạy trong khung giờ |

**Cách `jitter` tính:** giá trị trung bình là điểm giữa khoảng, độ lệch chuẩn bằng 1/6 độ rộng khoảng, kết quả bị cắt trong `[min, max]`. Nghĩa là phần lớn lần nghỉ (khoảng 68%) rơi vào **một phần ba giữa** của khoảng, còn các giá trị sát hai đầu hiếm gặp. Ví dụ `--delay-min 45 --delay-max 180`: trung bình 112 giây, khoảng 68% lần nghỉ nằm trong 90–135 giây.

Ví dụ:

```cmd
:: Nghỉ ngẫu nhiên 45-180 giây (mặc định)
python main.py run --schema schemas\schema.json --data data\data.csv --headless

:: Nghỉ ngẫu nhiên 30-120 giây
python main.py run --schema schemas\schema.json --data data\data.csv --delay-min 30 --delay-max 120 --headless

:: Nghỉ cố định 60 giây
python main.py run --schema schemas\schema.json --data data\data.csv --mode fixed --delay 60 --headless

:: Chỉ chạy từ 08:00 đến 22:00
python main.py run --schema schemas\schema.json --data data\data.csv --window 08:00-22:00 --headless

:: Chạy ban đêm, qua nửa đêm (22:00 -> 06:00)
python main.py run --schema schemas\schema.json --data data\data.csv --window 22:00-06:00 --headless
```

**Quy tắc cần nhớ:**

- `--delay-min` không được lớn hơn `--delay-max`; thời gian không được âm. Sai thì tool báo lỗi và không chạy.
- `--window` nhập dạng `HH:MM-HH:MM` (24 giờ). Khung giờ có giờ bắt đầu trùng giờ kết thúc bị từ chối.
- `--window` dùng được cùng mọi chế độ. `--mode window` bắt buộc phải kèm `--window`.
- Tool kiểm tra khung giờ **trước mỗi dòng**. Đang ngoài khung giờ thì chờ đến khi khung mở (cộng thêm 1–30 giây ngẫu nhiên). Dòng đang điền dở khi khung giờ đóng vẫn được điền nốt.
- `--dry-run` luôn rút ngắn thời gian nghỉ xuống tối đa 3 giây.
- Không có nút nhập giờ bắt đầu cụ thể cho một lần chạy. Muốn bắt đầu lúc 08:00 thì dùng `--window` hoặc [lập lịch](#9-chạy-theo-lịch).

### B. Tốc độ điền trong một lần gửi

| Thiết lập | Mặc định | Ý nghĩa |
|---|---|---|
| `--type-delay-min` / `--type-delay-max` | `20` / `80` ms | Mỗi ký tự gõ cách nhau ngẫu nhiên trong khoảng này |
| Nghỉ giữa các ô (trong code) | 0,15–0,6 giây | Nghỉ ngẫu nhiên sau mỗi ô, giống người chuyển từ ô này sang ô khác |

Gợi ý theo nhu cầu:

| Muốn | `--type-delay-min` | `--type-delay-max` |
|---|---|---|
| Nhanh (thử nghiệm) | 5 | 15 |
| Mặc định (cân bằng) | 20 | 80 |
| Chậm, giống người gõ thật | 80 | 200 |

Với mặc định, trung bình 50 ms mỗi ký tự, tức một câu 100 ký tự mất khoảng 5 giây. Ô ý kiến dài thì tốn thời gian nhiều hơn. `--type-delay-min` không được lớn hơn `--type-delay-max`.

Muốn đổi khoảng nghỉ giữa các ô: sửa giá trị `pause_between_fields=(0.15, 0.6)` trong `FormFiller.__init__` ở `filler.py`. Chưa có cờ dòng lệnh cho việc này.

### C. Thời gian chờ và thử lại

| Thiết lập | Mặc định | Chỉnh ở |
|---|---|---|
| Số lần thử lại khi lỗi mạng/timeout | 3 | `--retries 3` |
| Chờ giữa các lần thử lại (backoff) | 5s, 10s, 20s... tối đa 120s, lệch ±20% | Tự động |
| Chờ trang tải và thao tác tối đa | 30 giây | `timeout_ms` trong `FormFiller` (`filler.py`) |
| Chờ xác nhận sau khi bấm Gửi | 20 giây | `confirm_timeout_s` trong `FormFiller` (`filler.py`) |

Mạng chậm hoặc form nặng hay báo timeout: tăng `timeout_ms` (ví dụ 60000) và `--retries`. Nhớ rằng lỗi **sau khi đã bấm Gửi** không bao giờ được thử lại (xem [mục 8](#8-trạng-thái-dừng-và-tiếp-tục)).

### Ước tính tổng thời gian

Một dòng thường mất **20–35 giây** để điền (đo thực tế trên Google Form 3 trang). Công thức:

```
Tổng ≈ số dòng × (thời gian điền ≈ 25s) + (số dòng − 1) × khoảng nghỉ trung bình
```

| Số dòng | Nghỉ 5–10s | Nghỉ 30–120s | Nghỉ 45–180s |
|---|---|---|---|
| 12 | ~6,5 phút (đo thực tế: 7 phút 19 giây) | ~19 phút | ~26 phút |
| 100 | ~54 phút | ~2 giờ 45 phút | ~3 giờ 47 phút |
| 500 | ~4 giờ 30 phút | ~13 giờ 50 phút | ~19 giờ |

Con số ước tính, thực tế phụ thuộc mạng và độ dài nội dung.

### Chọn giãn cách nào?

| Tình huống | Gợi ý |
|---|---|
| Thử nghiệm trên form của bạn | `--delay-min 5 --delay-max 10` |
| Form khảo sát nội bộ, vài chục dòng | `--delay-min 30 --delay-max 120` |
| Form công khai, muốn giống người thật | `--delay-min 45 --delay-max 180` hoặc dài hơn, kèm `--window 08:00-22:00` |
| Rất nhiều dòng | Chia nhỏ mỗi ngày bằng `--limit 50`, kết hợp [lập lịch](#9-chạy-theo-lịch) |

Giãn cách dài và ngẫu nhiên giúp giảm khả năng bị hệ thống chống spam chặn, nhưng **không đảm bảo**. Form có giới hạn gửi theo thiết bị, địa chỉ IP hoặc tài khoản vẫn có thể từ chối.

Chia lô: `--limit N` chỉ chạy N dòng chưa xong; `--start-row N` bắt đầu từ dòng dữ liệu thứ N. Vì trạng thái được lưu, mỗi lần chạy lại tự tiếp tục từ dòng chưa xong.

---

## 8. Trạng thái, dừng và tiếp tục

Tool lưu trạng thái từng dòng trong thư mục `state\` (ví dụ `state\schema.json`) (ghi nguyên tử nên không hỏng khi dừng giữa chừng).

| Trạng thái | Ý nghĩa |
|---|---|
| `PENDING` | Chưa chạy, hoặc đang chạy dở khi bị dừng |
| `SUCCESS` | Đã gửi và xác nhận |
| `FAILED` | Thất bại, kèm lý do, số lần thử, ảnh chụp, thời gian |

Quy tắc:

- **Dừng:** nhấn `Ctrl+C`. Dòng đang chạy dở vẫn là `PENDING`.
- **Tiếp tục:** chạy lại đúng lệnh cũ; tool bỏ qua dòng `SUCCESS` và chạy tiếp.
- **Dòng bị sửa dữ liệu** sau khi đã chạy được coi là dòng mới (so sánh theo mã băm nội dung dòng).
- **Chạy lại dòng lỗi:** thêm `--retry-failed`.
- **Chạy lại tất cả:** thêm `--reset` (**sẽ gửi trùng** các dòng đã thành công trước đó).
- **Mỗi form nên có file trạng thái riêng** (`--state state\form2.json`). Dùng chung với form khác, tool sẽ báo lỗi.
- **Dry-run không ghi trạng thái.**

### Quy tắc retry (quan trọng)

| Tình huống | Xử lý |
|---|---|
| Lỗi mạng hoặc timeout **trước khi** bấm Gửi | Thử lại tự động với backoff tăng dần (khoảng 5s, 10s, 20s...), tối đa `--retries` lần |
| Lỗi dữ liệu hoặc cấu trúc form (giá trị không khớp lựa chọn, thiếu trường bắt buộc...) | Đánh dấu FAILED, không retry |
| **Đã bấm Gửi** nhưng không xác nhận được kết quả | Đánh dấu FAILED, **không bao giờ retry** để tránh gửi trùng |

Với trường hợp cuối, hãy mở tab Phản hồi của form kiểm tra tay trước khi dùng `--retry-failed`.

---

## 9. Chạy theo lịch

Dùng Task Scheduler của Windows. Ví dụ chạy 8h sáng mỗi ngày:

```cmd
schtasks /create /tn "AutoForm" /sc daily /st 08:00 /tr "cmd /c cd /d D:\FORM && python main.py run --schema schemas\schema.json --data data\data.csv --headless --yes --window 08:00-22:00 >> run.log 2>&1"
```

Xóa lịch:

```cmd
schtasks /delete /tn "AutoForm"
```

Lưu ý:

- Máy phải bật và không ngủ trong lúc chạy.
- Nhờ file trong `state\`, mỗi lần chạy tự tiếp tục từ dòng chưa xong, không gửi lại dòng đã xong.
- **Không dùng `--reset` hay `--retry-failed` trong tác vụ lặp lại.**
- Dùng mã thoát (`2` = có dòng lỗi) nếu muốn viết script cảnh báo.

---

## 10. Xử lý sự cố

| Triệu chứng | Nguyên nhân thường gặp | Cách xử lý |
|---|---|---|
| Mở `mo_dashboard.bat` báo cổng `8000` đang được dùng | Đã có một cửa sổ Dashboard đang chạy hoặc phần mềm khác chiếm cổng 8000 | Dùng lại tab `http://127.0.0.1:8000` đang mở, hoặc đổi cổng: `$env:AUTOFORM_PORT="8080"; python web_app.py` |
| Báo thiếu `fastapi` / `uvicorn` khi chạy `web_app.py` | Chưa cài thư viện web | Chạy `pip install -r requirements_web.txt` (hoặc bấm đúp `mo_dashboard.bat` để tự cài) |
| Báo lỗi khi bấm **Lưu ô** / **Lưu thay đổi** trên web với file `.xlsx` | File Excel đang mở trong Microsoft Excel nên Windows khóa ghi | Đóng file trong Excel rồi bấm lưu lại |
| Không sửa được dữ liệu trên web (báo 409) | Đang có tiến trình chạy điền form | Đợi chạy xong hoặc bấm **Dừng an toàn** ở Bước 4 trước khi sửa |
| `Không tìm thấy trường nhập liệu nào` | Dùng link `/edit`; form cần đăng nhập; trang chưa render xong | Dùng `/viewform`; tăng `--settle-ms 4000`; thử `--headed` để xem trang thật sự hiện gì |
| Báo "Mạng chưa networkidle" | Trang có analytics hoặc polling | Chỉ là cảnh báo, tool vẫn quét tiếp |
| `Schema chưa có ánh xạ` | Chưa chạy `map` | Chạy `map` hoặc lưu ánh xạ ở Bước 2 trên Dashboard trước |
| `Có N lỗi dữ liệu` | Trường bắt buộc thiếu dữ liệu, hoặc cột trống | Sửa nhanh trực tiếp trên Bước 2 của Dashboard, sửa file dữ liệu, hoặc dùng `--force` nếu chắc chắn |
| `'X' không khớp lựa chọn nào của '...'` | Giá trị trong file khác hẳn các lựa chọn của form | Sửa giá trị cho giống lựa chọn (trên Dashboard có gợi ý sẵn danh sách lựa chọn ở cột Sửa nhanh) |
| `Menu của '...' không hiển thị danh sách` | Menu thả xuống không mở được hoặc chậm | Chạy `--headed` (bỏ chọn ẩn trình duyệt) để xem; tăng `--retries` |
| `Bấm Next nhưng trang không chuyển` | Thiếu dữ liệu cho trường bắt buộc ở trang đó | Xem ảnh trong `screenshots\` (hoặc tab Bước 4 trên Dashboard) và nội dung lỗi hiển thị kèm theo |
| `Không tìm thấy nút Next hoặc Submit` | Nút có chữ lạ, hoặc form một-câu-mỗi-trang như Typeform | Xem [giới hạn](#11-giới-hạn-đã-biết) |
| `Đã bấm Submit nhưng không xác nhận được` | Trang cảm ơn khác thường, hoặc form báo lỗi sau khi gửi | **Kiểm tra tab Phản hồi**, xem ảnh lỗi, rồi mới quyết định chạy lại |
| `Không mở được trình duyệt` | Chưa cài Chromium | `python -m playwright install chromium` |
| `<file state> thuộc form khác` | Dùng chung file trạng thái giữa các form | Dùng `--state` riêng cho mỗi form, hoặc `--reset` |
| Chữ tiếng Việt hiển thị lạ trong cmd | Phông chữ cmd cũ | Gõ `chcp 65001`, dùng Windows Terminal, hoặc chuyển sang dùng Web Dashboard |
| Cảnh báo pandas về `dayfirst` | Ngày dạng `2026-01-15` | Vô hại, không ảnh hưởng kết quả |
| Form đổi câu hỏi sau khi quét | Schema cũ không còn khớp | Quét lại (`scan`) và ghép lại (`map`) |

Khi mỗi dòng thất bại, ảnh chụp toàn trang được lưu trong `screenshots\row<số dòng>_<thời gian>.png`. Đây là nguồn thông tin hữu ích nhất để biết form đang hiện gì lúc lỗi.

---

## 11. Giới hạn đã biết

- **CAPTCHA, xác minh người dùng:** không xử lý.
- **Form cần đăng nhập:** chưa có cờ CLI. Module có hỗ trợ `storage_state` của Playwright (phiên đăng nhập đã lưu) nhưng chưa được nối vào dòng lệnh.
- **Lựa chọn "Khác…" có ô nhập kèm:** ô nhập kèm chưa được điền.
- **Shadow DOM:** chưa quét xuyên qua.
- **Typeform và các form một-câu-mỗi-trang:** chỉ chạy được nếu có nút Next/Tiếp. Chưa kiểm thử trên Typeform và Microsoft Forms thật.
- **Trường chỉ xuất hiện ở trang sau (form nhiều trang):** được tự ghép với cột dữ liệu khi điểm khớp tên từ 80 trở lên. Nếu tên câu hỏi và tên cột khác xa nhau, trường đó bị bỏ qua (hoặc báo lỗi nếu bắt buộc). Hãy đặt tên cột gần với nội dung câu hỏi.
- **Xác nhận gửi thành công** dựa trên chuyển trang, mất ô nhập, hoặc xuất hiện lời cảm ơn; không đọc lại dữ liệu từ phía form.
- **Stealth chỉ ở mức cơ bản** (ẩn dấu hiệu tự động hóa, user-agent đồng bộ phiên bản), không đảm bảo qua mọi hệ thống chống bot.
- **Đã kiểm thử:** form mẫu cục bộ (HTML thường và ARIA, nhiều trang) và một Google Form 3 trang với 12 dòng dữ liệu (12/12 thành công). Các nền tảng khác chưa thử.

---

## 12. Cấu trúc dự án

```
D:\form\
├── README.md             # tài liệu hướng dẫn này
├── mo_dashboard.bat      # bấm đúp để mở Web Dashboard (http://127.0.0.1:8000)
├── web_app.py            # backend FastAPI + SSE + API sửa nhanh dữ liệu cho Web Dashboard
├── requirements_web.txt  # thư viện bổ sung cho Web Dashboard
├── web\                  # giao diện Web Dashboard (index.html, styles.css, app.js)
├── chay.bat              # menu dòng lệnh bấm đúp (CLI)
├── status.py             # xem nhanh trạng thái các dòng trên terminal
├── main.py               # CLI: scan / map / run
├── scanner.py            # quét DOM, trích xuất trường và nút điều hướng
├── mapper.py             # đọc dữ liệu, ghép cột, kiểm tra dữ liệu, hook LLM
├── filler.py             # điền từng loại trường, chuyển trang, xác nhận gửi
├── scheduler.py          # giãn cách, trạng thái và tiếp tục, retry, vòng lặp chạy lô
├── models.py             # mô hình dữ liệu pydantic (FormSchema...)
├── stealth.py            # khởi tạo Chromium với cấu hình chống phát hiện cơ bản
├── requirements.txt      # thư viện lõi
├── data\                 # ĐỂ FILE DỮ LIỆU CỦA BẠN VÀO ĐÂY (.csv .xlsx .json)
├── schemas\              # (sinh ra) schema mỗi form: kết quả quét + ánh xạ
├── state\                # (sinh ra) trạng thái từng dòng, mỗi form một file
├── screenshots\          # (sinh ra) ảnh chụp lỗi và dry-run
└── samples\              # form mẫu cục bộ để thử nghiệm
```

---

## 13. Cách tool hoạt động bên trong

### Quét (`scanner.py`)

Một đoạn JavaScript chạy trong trang (và trong từng iframe) để tìm:

- Control chuẩn: `input`, `textarea`, `select`.
- Control tùy biến ARIA: `role=radio|checkbox|listbox|combobox|textbox`, `contenteditable`.
- Ngữ cảnh mỗi trường: nhãn (từ `label`, `aria-labelledby`, `aria-label`, tiêu đề câu hỏi gần nhất), `placeholder`, `name`, `id`, bắt buộc hay không, danh sách tùy chọn.
- Nút điều hướng: Next, Submit, Back (nhận diện bằng tiếng Việt và tiếng Anh).

Bộ lọc bỏ qua: input ẩn, ô honeypot, ô tìm kiếm, ô reCAPTCHA, và control ở trang đã ẩn.

Nhóm radio/checkbox được gom theo `name` hoặc theo khung chứa ARIA. Mỗi trường nhận một `selector` CSS ổn định (ưu tiên `id`, rồi `name`, rồi đường dẫn tương đối).

### Ghép (`mapper.py`)

Điểm khớp giữa trường và cột lấy từ: độ tương đồng chuỗi sau khi bỏ dấu và chuẩn hóa, cộng thêm nhóm nghĩa (email, điện thoại, họ tên, địa chỉ...). Hai bên cùng nhóm nghĩa thì điểm tối thiểu là 95; khác nhóm nghĩa thì bị hạ điểm (tránh nhầm email với điện thoại). Với trường có lựa chọn, giá trị mẫu của cột khớp lựa chọn thì được cộng điểm. Cuối cùng ghép tham lam theo điểm giảm dần, mỗi cột chỉ gán cho một trường.

### Điền (`filler.py`)

- **Văn bản:** click lấy focus, xóa nội dung cũ, gõ từng ký tự với độ trễ ngẫu nhiên (20–80 ms), kích hoạt các sự kiện `input`, `change`, `blur`; nếu trang nuốt phím thì dự phòng bằng điền thẳng.
- **Radio, checkbox, dropdown:** khớp giá trị với chữ của lựa chọn rồi click đúng phần tử. Dropdown tùy biến được mở, chờ danh sách hiện đầy đủ (hỗ trợ menu có hiệu ứng chuyển động), rồi chọn.
- **Phần tử bị che:** thử click thường, rồi click cưỡng bức, rồi click bằng JavaScript.
- **Form nhiều trang:** mỗi trang được quét lại ngay lúc đó; bấm Next đến khi gặp nút Gửi. Nếu bấm Next mà trang không đổi thì báo lỗi kèm thông báo của form.
- **Xác nhận:** sau khi bấm Gửi, đợi tối đa 20 giây: URL đổi, ô nhập biến mất, hoặc xuất hiện lời cảm ơn.
- **Lỗi:** chụp ảnh vào `screenshots\`.

### Chạy lô (`scheduler.py`)

Với mỗi dòng: chờ khung giờ nếu cần, điền (có retry theo quy tắc ở [mục 8](#8-trạng-thái-dừng-và-tiếp-tục)), ghi trạng thái, nghỉ theo chế độ giãn cách, rồi sang dòng kế.
