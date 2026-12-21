# deploy

Серверный запуск DataMatrix Verifier в Docker за существующим Caddy.

Предполагается, что на сервере уже работает Caddy в отдельном compose-проекте
(например, `deploy_default`) и его адрес задан в `SITE_ADDRESS`.

## Запуск

```bash
cd /opt/datamatrix/deploy
docker compose up -d --build
```

Контейнер `datamatrix` слушает `8501` и подключён к внешней сети
`deploy_default`. Если сеть называется иначе:

```bash
WEB_NETWORK=my_caddy_network docker compose up -d --build
```

## Обновление кода

Код репозитория монтируется в контейнер (`..:/app:ro`), поэтому после
`git pull` достаточно перезапустить контейнер — изменения подхватятся без
пересборки:

```bash
git pull
docker compose restart
```

### Если после `restart` версия осталась старой

`docker compose restart` **не перечитывает** `docker-compose.yml` и не
добавляет новые тома в уже существующий контейнер. Контейнер, созданный до
появления монтирования `..:/app:ro` (или созданный не из этого compose-файла,
например в Portainer со старой копией стека), продолжает работать с кодом из
образа, поэтому и нужно пересоздание.

Один раз пересоздайте контейнер из актуального compose-файла:

```bash
cd /opt/datamatrix/deploy
git pull
docker compose up -d --force-recreate
```

Проверить, что в контейнере действительно смонтирован репозиторий (версия
должна совпадать с `version.py` в репозитории):

```bash
docker compose exec datamatrix cat /app/version.py
docker inspect -f '{{range .Mounts}}{{.Type}} {{.Source}} -> {{.Destination}}{{"\n"}}{{end}}' \
  "$(docker compose ps -q datamatrix)"
```

Если в выводе `docker inspect` есть `bind ... -> /app`, то последующие
обновления применяются обычной парой `git pull` + `docker compose restart`.
Если монтирования нет — контейнер всё ещё старый (или стек в Portainer не
обновлён); нужно пересоздать его из этого `docker-compose.yml`.

Пересборка (`--build`) нужна только если изменились `requirements.txt` или
`Dockerfile`:

```bash
git pull
docker compose up -d --build --force-recreate
```

## Caddy

Замените конфиг Caddy на `deploy/Caddyfile` (сначала сделайте резервную копию)
и перезагрузите Caddy:

```bash
docker exec deploy-caddy-1 caddy reload --config /etc/caddy/Caddyfile
```

Конфиг проксирует весь сайт на `datamatrix:8501`; старый статический лендинг и
`/api/*` больше не используются.

## Проверка

```bash
curl -fsS https://<домен>/api/version
curl -fsS -o /dev/null -w '%{http_code}\n' https://<домен>/
docker compose ps
docker compose logs --tail=100
```

Если контейнер не стартует, `docker compose logs datamatrix` покажет причину.
