# The type checker for the page. Development only: `web/` is mounted when it runs.
FROM node:26-alpine@sha256:86e5f875d14818ce8131f24a3e8936c20694140045b8f03b645e60534852424e
WORKDIR /check
COPY package.json package-lock.json tsconfig.json ./
RUN npm ci --ignore-scripts --no-fund --no-audit
USER node
CMD ["node_modules/.bin/tsc", "--project", "tsconfig.json"]
