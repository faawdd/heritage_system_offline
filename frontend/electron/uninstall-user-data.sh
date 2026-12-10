#!/bin/sh
set -eu

APP_DATA_NAME='heritage-frontend'
PRODUCT_DATA_NAME='文物综合管理平台（离线版）'
APP_ID='org.shanshan.heritage.desktop'

remove_user_data() {
  user_home=$1
  [ -n "$user_home" ] || return 0
  for app_data_name in "$APP_DATA_NAME" "$PRODUCT_DATA_NAME" "$APP_ID"; do
    rm -rf "$user_home/.config/$app_data_name"
    rm -rf "$user_home/.cache/$app_data_name"
    rm -rf "$user_home/.local/share/$app_data_name"
    rm -rf "$user_home/Library/Application Support/$app_data_name"
    rm -rf "$user_home/Library/Caches/$app_data_name"
  done
  rm -rf "$user_home/.heritage-system"
}

case "${1:-}" in
  remove|purge|0)
    for user_home in /root /home/*; do
      [ -d "$user_home" ] && remove_user_data "$user_home"
    done
    exit 0
    ;;
  upgrade|1)
    exit 0
    ;;
  --confirm)
    printf 'This permanently deletes this application\047s local database, uploads, backups, logs, and settings.\n'
    printf 'Type DELETE to continue: '
    IFS= read -r confirmation
    [ "$confirmation" = 'DELETE' ] || exit 1
    remove_user_data "${HOME:-}"
    exit 0
    ;;
  *)
    printf 'Run with --confirm to remove this user\047s data before deleting the application.\n' >&2
    exit 2
    ;;
esac