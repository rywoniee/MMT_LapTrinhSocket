# MMT_LapTrinhSocket — Tìm thiết bị trong LAN và giao diện dòng lệnh

Ứng dụng dùng UDP broadcast để tự động tìm các máy đang chạy cùng chương trình trong mạng LAN. Máy gửi thông báo ngay khi khởi động, sau đó gửi mỗi **3 giây** và gửi lại ngay khi đổi trạng thái (`online` hoặc `away`). Nếu **10 giây** không nhận được gói hợp lệ từ một máy, máy đó bị loại khỏi `/list`. Do chương trình kiểm tra mỗi giây, thông báo ngoại tuyến thường xuất hiện sau khoảng **10–11 giây** kể từ gói cuối.

Giao diện dùng `prompt_toolkit` và `patch_stdout()` để giữ nguyên nội dung đang gõ và vị trí con trỏ khi có tin nhắn hoặc thông báo mới.

## Cài đặt và chạy

Sử dụng Python 3.10 trở lên để chạy ứng dụng và các bài kiểm thử. Các bài test yêu cầu `unittest.asserNoLogs`. Đã kiểm thử trên Windows với Python 3.14.4, `prompt_toolkit` 3.0.53 và gói phụ thuộc `wcwidth` 0.9.6.

File `requirements.txt` khai báo gói `prompt_toolkit` dùng cho giao diện dòng lệnh (terminal UI). Hãy cài đặt file này để sử dụng chế độ CLI và chạy kiểm thử; không cần cài thêm framework test riêng. Chế độ Web chỉ sử dụng thư viện chuẩn của Python nên có thể khởi chạy mà không cần `prompt_toolkit`.

Trong PowerShell:

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Chạy hai lệnh dưới đây ở hai cửa sổ terminal riêng hoặc trên hai máy cùng mạng LAN:

```powershell
.\.venv\Scripts\python.exe -X utf8 main.py --ui cli --name username_1 --port 5001
.\.venv\Scripts\python.exe -X utf8 main.py --ui cli --name username_2 --port 5002
```

Các máy dùng chung cổng UDP `9999` (`--udp-port`). Khi chạy nhiều phiên trên cùng một máy, đặt `--port` khác nhau. Địa chỉ broadcast mặc định là `255.255.255.255`. Nếu cần, đặt `--bcast` thành địa chỉ broadcast của mạng con đang dùng.

## Lệnh trong terminal

| Lệnh | Chức năng |
| --- | --- |
| `/list` | Hiện số thứ tự, tên, IP và trạng thái của các máy đang hoạt động. |
| `/status online` hoặc `/status away` | Đổi trạng thái và thông báo ngay qua UDP. |
| `/help` | Hiện danh sách lệnh. |
| `/chat Minh` hoặc `/chat 1` | Chọn người chat theo tên hoặc số trong lần `/list` gần nhất. Dùng số nếu trùng tên. |
| Văn bản thường | Gửi tin nhắn cho người đang chat. |
| `/send <đường_dẫn>` | Gửi tệp. Dùng dấu ngoặc kép nếu đường dẫn có dấu cách. |
| `/leave` | Thoát cuộc trò chuyện hiện tại. |
| `/quit` | Thoát ứng dụng. |

## Kiểm tra nhanh

1. Chạy `/list` ở cả hai cửa sổ. Đổi trạng thái của Minh bằng `/status away` và kiểm tra trạng thái mới ở cửa sổ của Quan.
2. Mở cuộc trò chuyện, gõ một dòng ở cửa sổ của Quan nhưng chưa nhấn Enter, rồi di chuyển con trỏ vào giữa dòng. Gửi một tin nhắn từ Minh và kiểm tra dòng đang gõ cùng vị trí con trỏ.
3. Thoát phiên của Minh bằng `/quit`. Chờ khoảng 10–11 giây kể từ gói cuối, rồi kiểm tra thông báo ngoại tuyến và chạy lại `/list`.

Chạy bộ kiểm thử tự động:

```powershell
.\.venv\Scripts\python.exe -B -X utf8 tests/run_tests.py all
```
