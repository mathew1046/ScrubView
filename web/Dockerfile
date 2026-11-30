FROM node:24.22.1-bookworm-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN VITE_API_MODE=live npm run build

FROM caddy:2.11.9-alpine
COPY --from=build /app/dist/ /srv/
COPY Caddyfile /etc/caddy/Caddyfile
