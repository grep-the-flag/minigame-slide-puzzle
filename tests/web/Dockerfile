# The type checker for the page. Development only: `web/` is mounted when it runs.
FROM node:22-alpine@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498
WORKDIR /check
COPY package.json package-lock.json tsconfig.json ./
RUN npm ci --ignore-scripts --no-fund --no-audit
USER node
CMD ["node_modules/.bin/tsc", "--project", "tsconfig.json"]
