# MMT_LapTrinhSocket

## Structure


## How to run
Run the web-app:

```bash
python main.py --name user_name --port 5001 --web-port 8001
```
### 1. Chạy trên 2 máy tính trong cùng mạng LAN / Wi-Fi (Khuyến nghị)
- **Máy 1:**
```bash
python main.py --name Quan --port 5001 --udp-port 9999 --web-port 8001
```
- **Máy 2:**
```bash
python main.py --name Minh --port 5002 --udp-port 9999 --web-port 8002
```

You can change the port and the web-port to suit to your needs:
- port: the port that listening TCP
- web-port: web interface portal
