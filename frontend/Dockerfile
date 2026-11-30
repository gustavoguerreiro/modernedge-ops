# Two stages: build the static interface with Node, then serve it with nginx,
# which also forwards /api to the backend (nginx.conf).

FROM node:20-alpine AS build
WORKDIR /app
# Dependencies first, so they are cached until package-lock.json changes.
COPY package.json package-lock.json ./
RUN npm ci
COPY tsconfig.json vite.config.ts index.html ./
COPY src ./src
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
