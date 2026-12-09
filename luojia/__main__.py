import uvicorn

from .service import Settings

if __name__ == "__main__":
    uvicorn.run("luojia.api:app", host="127.0.0.1", port=Settings.load().PORT)
