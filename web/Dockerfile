FROM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY . .
ARG VITE_API_URL=
ENV VITE_API_URL=${VITE_API_URL}
RUN npm run build

FROM nginx:1.27-alpine

# nginx's official entrypoint renders this template using runtime PORT and BACKEND_UPSTREAM.
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY nginx-entrypoint.sh /usr/local/bin/railway-nginx-entrypoint.sh
COPY --from=build /app/dist /usr/share/nginx/html

RUN chmod 0755 /usr/local/bin/railway-nginx-entrypoint.sh

ENV PORT=80
EXPOSE 80

ENTRYPOINT ["/usr/local/bin/railway-nginx-entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
