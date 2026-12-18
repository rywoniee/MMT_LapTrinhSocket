# MMT_LapTrinhSocket

Ứng dụng nhắn tin và chia sẻ tệp trực tiếp giữa các máy trong mạng LAN IPv4. UDP broadcast dùng để tự động tìm thiết bị. TCP dùng để trao đổi tin nhắn và truyền tệp. Bạn có thể dùng giao diện Web hoặc dòng lệnh (CLI).

## Cấu trúc thư mục

```text
MMT_LapTrinhSocket/
├── core/                   # Xử lý kết nối và dữ liệu P2P
│   ├── __init__.py
│   ├── models.py           # Mô hình dữ liệu
│   ├── protocol.py         # Định dạng và đóng gói dữ liệu
│   ├── discovery.py        # Khám phá thiết bị qua UDP
│   ├── chat.py             # Kết nối TCP và truyền tin nhắn
│   └── file_transfer.py    # Gửi và nhận tệp qua TCP
├── web/
│   ├── web_app.py          # Máy chủ HTTP cục bộ
│   └── index.html          # Giao diện Web
├── downloads/              # Thư mục lưu tệp nhận được, tạo khi chạy
├── tests/                  # Bộ kiểm thử
├── cli.py                  # Giao diện dòng lệnh
├── main.py                 # Điểm khởi chạy ứng dụng
├── requirements.txt        # Thư viện cần cho CLI và kiểm thử
└── README.md
```

## Khởi chạy chương trình

Dùng Python 3.10 trở lên. Chạy các lệnh bên dưới từ thư mục gốc của dự án.

### Giao diện Web (mặc định)

Chế độ Web dùng thư viện chuẩn của Python.

```powershell
python main.py --name username --port 5001 --web-port 8001
```

Mở [http://127.0.0.1:8001](http://127.0.0.1:8001) trên máy đang chạy chương trình. Nhấn Ctrl+C trong cửa sổ terminal để thoát.

### Giao diện dòng lệnh (CLI)

Tạo môi trường ảo và cài `prompt_toolkit` trong PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Chạy mỗi lệnh sau trong một cửa sổ terminal riêng hoặc trên một máy khác trong cùng mạng LAN. Nếu dùng hai máy, cài thư viện trên cả hai máy.

```powershell
.\.venv\Scripts\python.exe -X utf8 main.py --ui cli --name username_1 --port 5001
.\.venv\Scripts\python.exe -X utf8 main.py --ui cli --name username_2 --port 5002
```

Tin nhắn và thông báo mới xuất hiện trong khi bạn gõ, đồng thời giữ nguyên nội dung đang nhập và vị trí con trỏ. Dùng `/quit` để thoát.

### Tham số

| Tham số | Ý nghĩa |
| --- | --- |
| `--name NAME` | Tên hiển thị, bắt buộc. Dùng dấu ngoặc kép nếu tên có khoảng trắng. Chương trình bỏ khoảng trắng ở hai đầu, không chấp nhận tên rỗng và thay dấu gạch đứng bằng `_`. |
| `--ui` | Chọn `web` (mặc định) hoặc `cli`. |
| `--port PORT` | Cổng TCP để nhắn tin và truyền tệp, mặc định `5001`. |
| `--udp-port PORT` | Cổng UDP để tìm thiết bị, mặc định `9999`. Các phiên cần dùng cùng cổng UDP để tìm thấy nhau. |
| `--web-port PORT` | Cổng HTTP cục bộ, mặc định `8001`. Chỉ dùng ở chế độ Web. |
| `--bcast IPV4` | Địa chỉ IPv4 đích của UDP broadcast, mặc định `255.255.255.255`. Có thể đặt địa chỉ broadcast của mạng con đang dùng. |
| `--help` | Xem danh sách tham số. |

## Lưu ý khi chạy trên mạng LAN

- Kết nối các máy vào cùng mạng LAN IPv4. Khi chạy nhiều phiên trên một máy, dùng cổng TCP khác nhau và dùng cổng HTTP khác nhau nếu có nhiều phiên Web.
- Nếu Windows Firewall chặn kết nối, vào **Windows Security → Firewall & network protection → Allow an app through firewall → Change settings**. Chọn đúng `python.exe` đang dùng, chẳng hạn `.venv\Scripts\python.exe`, và cho phép trên mạng **Private** nếu đó là mạng bạn tin cậy. [Hướng dẫn của Microsoft](https://support.microsoft.com/en-us/windows/security/firewall/risks-of-allowing-apps-through-windows-firewall).
- Nếu các phiên trên cùng một máy không thấy nhau, có thể thử thêm `--bcast 127.255.255.255` vào cả hai lệnh. Nếu hệ điều hành không chuyển gói broadcast đến nhiều phiên trên cùng một máy, hãy thử trên hai máy trong cùng mạng LAN.

Chương trình gửi thông báo UDP ngay khi khởi động, sau đó mỗi **3 giây** và ngay khi trạng thái thay đổi. Nếu không nhận được thông báo hợp lệ từ một thiết bị đã được tìm thấy qua UDP trong **10 giây**, chương trình đánh dấu thiết bị đó ngoại tuyến ở lần kiểm tra tiếp theo. Thiết bị chỉ được nhận diện qua TCP vẫn hiển thị trong khi kết nối còn hoạt động.

## Lệnh trong terminal

| Lệnh | Chức năng |
| --- | --- |
| `/list` | Liệt kê số thứ tự, tên, IP và trạng thái của các thiết bị đang hoạt động. |
| `/status online` hoặc `/status away` | Đổi trạng thái và gửi thông báo UDP ngay. |
| `/chat Minh` hoặc `/chat 1` | Chọn người chat theo tên chính xác hoặc số trong lần `/list` gần nhất. Dùng số thứ tự nếu trùng tên. |
| Văn bản thường | Gửi tin nhắn đến người đang chat. |
| `/send <đường_dẫn>` | Gửi tệp đến người đang chat. Ví dụ `/send "C:\Tai lieu\bao cao.txt"`. Tệp nhận được lưu trong `downloads/` bên dưới thư mục chạy chương trình. |
| `/leave` | Rời cuộc trò chuyện hiện tại. |
| `/help` | Xem hướng dẫn lệnh. |
| `/quit` | Thoát ứng dụng. |

## Kiểm thử

1. Chạy hai phiên CLI và nhập `/list` ở cả hai cửa sổ. Đổi trạng thái của Minh bằng `/status away` rồi kiểm tra ở cửa sổ của Quan.
2. Từ cửa sổ của Quan, dùng `/chat Minh`, gửi một tin nhắn và một tệp nhỏ. Kiểm tra thông báo đến và thư mục `downloads/` của Minh.
3. Thoát phiên của Minh bằng `/quit`. Sau khoảng 10–11 giây kể từ thông báo UDP cuối, chạy lại `/list` ở cửa sổ của Quan.

Sau khi cài thư viện cho CLI, chạy bộ kiểm thử tự động bằng lệnh sau. Có thể thay `all` bằng `unit` hoặc `integration` để chạy từng nhóm.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 tests/run_tests.py all
```
