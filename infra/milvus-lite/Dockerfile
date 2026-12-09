FROM python:3.11-slim
RUN pip install --no-cache-dir milvus-lite==3.2.2 pymilvus==3.0.4
CMD ["milvus-lite", "server", "--host", "0.0.0.0", "--port", "19530", "--data-dir", "/var/lib/luojia"]
