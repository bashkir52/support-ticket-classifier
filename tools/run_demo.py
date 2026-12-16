import socket
from threading import Thread
import webbrowser

import uvicorn


HOST = "127.0.0.1"
PORT = 8000


class DemoServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets)
        if self.started:
            url = f"http://{HOST}:{self.config.port}/"
            print(f"Откройте {url} в браузере. Для остановки нажмите Ctrl+C.")
            Thread(target=webbrowser.open, args=(url,), daemon=True).start()


def main():
    with socket.socket() as sock:
        try:
            sock.bind((HOST, PORT))
        except OSError:
            sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config("app.main:app", host=HOST, port=port, access_log=False)
        try:
            DemoServer(config).run(sockets=[sock])
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
