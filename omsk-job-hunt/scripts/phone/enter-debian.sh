#!/data/data/com.termux/files/usr/bin/bash
# Вход в Debian под proot. Использование: enter-debian.sh [файл [арги...]]
# Без аргументов — интерактивный bash. Биндим /sdcard и $HOME (как /host),
# чтобы из Debian были видны артефакты и rootfs-независимые скрипты.
ROOT="$HOME/debian-rootfs"
# LD_PRELOAD=libtermux-exec перехватывает execve в трейси и переписывает
# гостевые /bin,//usr/bin/* на пути Termux — proot получает мусор и падает
# с ENOENT. Убираем preload у proot.
exec env -u LD_PRELOAD proot --link2symlink -0 -r "$ROOT" \
  -b /dev -b /proc -b /sys -b /sdcard -b "$HOME:/host" \
  -w /root /usr/bin/env -i \
  HOME=/root TERM="${TERM:-xterm-256color}" \
  PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  /bin/bash "$@"
