FROM mcr.microsoft.com/devcontainers/python:3.14

USER vscode
RUN curl -fsSL https://opencode.ai/install | bash -s -- --no-modify-path
ENV PATH="/home/vscode/.opencode/bin:${PATH}"

USER root
RUN mkdir -p /home/vscode/.local/share/opencode \
    && chown -R vscode:vscode /home/vscode/.local
