FROM node:24-alpine AS dependencies
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM dependencies AS build
COPY . .
ENV VITE_API_URL=/api
RUN npm run build

FROM dependencies AS production
RUN npm prune --omit=dev

FROM node:24-alpine
WORKDIR /app
COPY package.json ./
COPY --from=production /app/node_modules ./node_modules
COPY --from=build /app/build ./build
USER node
CMD ["npm", "run", "start"]
