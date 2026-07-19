FROM python:3.12-slim

ARG PRIZMA_STACK_REVISION=unknown
ARG PRIZMA_STACK_INSTANCE=unknown

LABEL io.prizma.image="stack-runtime" \
      io.prizma.clawbus-commit="1a899191922b8233ab821424f650ee2112347890" \
      io.prizma.stack-revision="${PRIZMA_STACK_REVISION}" \
      io.prizma.instance="${PRIZMA_STACK_INSTANCE}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/prizma-agent-stack
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY ops ./ops

# pyproject.toml pins Clawbus to the exact commit recorded in versions.lock.yaml.
RUN python -m pip install --no-cache-dir .

CMD ["prizma-demo-agent"]
