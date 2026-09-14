# Static dashboard on Cloud Run. Two stages so node never ships to production.
FROM node:18-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
# Cloud Run sends traffic to $PORT (8080 by default) and nginx defaults to 80,
# so the listen directive is templated at start-up.
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
ENV PORT=8080
EXPOSE 8080
