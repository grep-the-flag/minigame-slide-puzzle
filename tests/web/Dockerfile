# The type checker for the page. Development only: `web/` is mounted when it runs.
FROM node:26-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33
WORKDIR /check
COPY package.json package-lock.json tsconfig.json ./
RUN npm ci --ignore-scripts --no-fund --no-audit
USER node
CMD ["node_modules/.bin/tsc", "--project", "tsconfig.json"]
