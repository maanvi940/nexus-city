FROM node:20-alpine

WORKDIR /app
COPY package.json .
RUN npm install --omit=dev

COPY src/ ./src/

EXPOSE 3001
HEALTHCHECK --interval=10s --timeout=5s --retries=5 \
    CMD wget -qO- http://localhost:3001/health || exit 1

CMD ["node", "src/index.js"]
