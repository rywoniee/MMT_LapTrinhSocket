# MMT_LapTrinhSocket

## Cấu trúc thư mục

```text
MMT_LapTrinhSocket/
├── core/                   # Tầng xử lý mạng & nghiệp vụ P2P (Backend)
│   ├── __init__.py
│   ├── models.py           # Mô hình dữ liệu
│   ├── protocol.py         # Định dạng & đóng gói gói tin
│   ├── discovery.py        # Khám phá peer qua UDP
│   ├── chat.py             # Truyền nhận tin nhắn TCP
│   └── file_transfer.py    # Truyền nhận tệp tin TCP
├── web/                    # Tầng giao diện & máy chủ cục bộ (Frontend)
│   ├── web_app.py          # HTTP Server điều hướng API
│   └── index.html          # Giao diện người dùng
├── downloads/              # Thư mục lưu tệp tải về
├── main.py                 # File chạy duy nhất của toàn bộ ứng dụng
└── README.md               # Tài liệu hướng dẫn
```

## Khởi chạy chương trình
Trong terminal, sử dụng câu lệnh:

```bash
python main.py --name user_name --port 5001 --web-port 8001
```
Trong đó:
    - port: cổng lắng nghe TCP
    - web-port: cổng giao diện web

## Lưu ý khi chạy chương trình
Để giao tiếp UDP Broadcast (port 9999) hoạt động thông suốt trên cả 2 chiều, cần lưu ý:
    - Các thiết bị phải kết nối vào cùng một mạng LAN (chế độ Private Netwwork)
    - Cho phép python.exe đi qua Windows Defender Firewall trên cả hai chiều Inbound và Outbound, các bước thực hiện:
        + Bước 1: Chọn Start, tìm kiếm và mở Windows Defender FireWall
        + Bước 2: Ở thanh bên trái, chọn Allow an app or feature through Windows Defender Firewall -> chọn Change settings
        + Bước 3: Tìm trong danh sách mục Python và python.exe, tích vào cả hai ô Private và Public -> chọn OK
