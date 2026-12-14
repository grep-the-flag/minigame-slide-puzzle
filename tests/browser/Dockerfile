# A browser for the tests. Development only: the version in requirements.in is this image's, and the
# two are raised together.
FROM mcr.microsoft.com/playwright/python:v1.66.0-noble@sha256:3bf4f79ee1a783259b966e0b6f5ec2275c50090afdcb08b12bb4cc03d53396d0
COPY requirements.txt /
RUN pip install --no-cache-dir --require-hashes --only-binary :all: --break-system-packages -r /requirements.txt
WORKDIR /checks
COPY inside.py /checks/
USER pwuser
CMD ["python3", "-m", "pytest", "-p", "no:cacheprovider", "-q", "inside.py"]
