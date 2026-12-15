FROM node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
ENV NPM_CONFIG_UPDATE_NOTIFIER=false NPM_CONFIG_FUND=false NPM_CONFIG_AUDIT=false
WORKDIR /engine
COPY package.json package-lock.json ./
# npm ci refuses any tarball whose hash differs from the lockfile; --ignore-scripts keeps install hooks from running.
RUN npm ci --ignore-scripts && npm cache clean --force
USER node
