
#checkov:skip=CKV_DOCKER_3:Ensure that a user for the container has been created
#checkov:skip=CKV_DOCKER_2:Ensure that HEALTHCHECK instructions have been added to container images
FROM public.ecr.aws/docker/library/python:3.13-slim
WORKDIR /app

COPY . .
RUN pip install .
RUN pip install aws-opentelemetry-distro>=0.10.1

ENV AWS_REGION=eu-central-1
ENV AWS_DEFAULT_REGION=eu-central-1
ENV DOCKER_CONTAINER=1

RUN useradd -m -u 1000 bedrock_agentcore
USER bedrock_agentcore

EXPOSE 8080
EXPOSE 8000

CMD ["opentelemetry-instrument", "python", "-m", "readiness_agent"]
