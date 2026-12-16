from threading import Thread
import webbrowser

import uvicorn


HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}/"


class DemoServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets)
        if self.started:
            Thread(target=webbrowser.open, args=(URL,), daemon=True).start()


if __name__ == "__main__":
    config = uvicorn.Config("app.main:app", host=HOST, port=PORT, access_log=False)
    try:
        DemoServer(config).run()
    except KeyboardInterrupt:
        pass
