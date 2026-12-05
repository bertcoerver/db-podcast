# shellcheck shell=bash
#
# The environment every db-podcast command in this add-on runs with. Expects
# bashio to be loaded.

export HOME="/data/home"
mkdir -p "${HOME}"
# Run from /data so a stray .env lookup finds nothing of anybody else's.
cd /data

DB_PODCAST_APP_KEY="$(bashio::config 'app_key')"
DB_PODCAST_REFRESH_TOKEN="$(bashio::config 'refresh_token')"
DB_PODCAST_LIBRARY="$(bashio::config 'library')"
DB_PODCAST_REMOTE_ROOT="$(bashio::config 'remote_root')"
DB_PODCAST_OWNER_EMAIL="$(jq -r '.owner_email // ""' /data/options.json)"
# The list as db-podcast reads it: comma-separated, names and spaces and all.
DB_PODCAST_FEEDS="$(jq -r '(.feeds // []) | join(",")' /data/options.json)"
export DB_PODCAST_APP_KEY DB_PODCAST_REFRESH_TOKEN DB_PODCAST_LIBRARY \
    DB_PODCAST_REMOTE_ROOT DB_PODCAST_FEEDS DB_PODCAST_OWNER_EMAIL

# `db-podcast serve`: when to sync, where the subscribe URLs are kept between
# restarts, and who may open the GUI — only Home Assistant's ingress proxy.
DB_PODCAST_SCHEDULE="$(jq -r '(.schedule // []) | join(",")' /data/options.json)"
export DB_PODCAST_SCHEDULE
export DB_PODCAST_URLS="/data/feed-urls.json"
# What the panel's podcast tabs switch on and tick; /media is read only.
export DB_PODCAST_SELECTION="/data/selection.json"
# The trimmed copies of episodes. They can be made again, and are left out of
# backups (config.yaml's backup_exclude).
export DB_PODCAST_TRIMMED="/data/trimmed"
export DB_PODCAST_GUI_FROM="172.30.32.2"
# fetchit's word that it downloaded something (/api/fetched) comes from an
# address that changes, so it goes by this token instead.
DB_PODCAST_API_TOKEN="$(jq -r '.api_token // ""' /data/options.json)"
export DB_PODCAST_API_TOKEN
# Yoto playlists: the app's client ID, and where the sign-in and the playlists
# made so far are kept.
DB_PODCAST_YOTO_CLIENT_ID="$(jq -r '.yoto_client_id // ""' /data/options.json)"
export DB_PODCAST_YOTO_CLIENT_ID
export DB_PODCAST_YOTO="/data/yoto.json"
