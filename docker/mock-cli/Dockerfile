# Mock CLI 测试镜像：仅含 Python 与项目内 mock_cli 模块，默认无外网运行。
FROM python:3.12-slim
WORKDIR /opt/superagent
COPY backend/app /opt/superagent/app
ENV PYTHONPATH=/opt/superagent
ENV PYTHONUNBUFFERED=1
USER 1000:1000
WORKDIR /workspace
# 不设 ENTRYPOINT，由 Runtime LaunchSpec 传入 python -m app.runtime.mock_cli
