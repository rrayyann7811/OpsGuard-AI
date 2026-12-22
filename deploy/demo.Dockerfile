FROM node:24-bookworm-slim
WORKDIR /app
COPY services/package*.json ./
RUN npm ci --omit=dev
COPY services/ ./
USER node
