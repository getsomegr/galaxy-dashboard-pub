FROM docker:28-cli AS cli
FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 galaxy
COPY --from=cli /usr/local/bin/docker /usr/local/bin/docker

WORKDIR /app
COPY server.py launch.py setup_wizard.py ./
COPY proto/ proto/
COPY demo/demo-data.json demo/
ENV GALAXY_HOST=0.0.0.0 GALAXY_PORT=8766 PYTHONDONTWRITEBYTECODE=1
USER galaxy
EXPOSE 8766
CMD ["python", "-u", "launch.py"]
