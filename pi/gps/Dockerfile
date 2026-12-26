# 釘版本 + digest(和 VPS 上的 gps-relay 同一個基底映像);升級時改這裡
FROM python:3.12-alpine@sha256:cacea6413405af7efdaae645a67f890109dc8a3b5f138162491a2e56e87306a8
COPY app.py /app.py
CMD ["python", "-u", "/app.py"]
