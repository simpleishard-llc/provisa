# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# REQ-2421: mounts the control-plane DB's own disk (main.tf google_compute_disk.control_db,
# attached as device provisa-control-db) at /var/lib/provisa-control-db. One source for both
# callers: the coordinator's startup script (main.tf local.control_db_mount, read with file()) and
# scripts/move-control-db.sh, which runs it on the live coordinator once before the data move.
#
# mkfs runs only on a blank device (blkid finds no filesystem), so a reboot, an instance swap or a
# disk made from a snapshot keeps its data. The device name, not the disk's name, is what this
# reads: a blue/green test copy is attached under the same device name and mounts the same way.
dev=/dev/disk/by-id/google-provisa-control-db
[ -e "$dev" ] || { echo "$dev is not attached: the control DB has no disk" >&2; exit 1; }
if ! blkid "$dev" >/dev/null 2>&1; then
  mkfs.ext4 -m 0 -E lazy_itable_init=0,lazy_journal_init=0,discard "$dev"
fi
mkdir -p /var/lib/provisa-control-db
grep -q "^$dev " /etc/fstab || echo "$dev /var/lib/provisa-control-db ext4 discard,defaults,nofail 0 2" >> /etc/fstab
mountpoint -q /var/lib/provisa-control-db || mount /var/lib/provisa-control-db
# Docker's restart policy brings control-db back on a wake that runs none of this script; a
# container started before the disk is mounted would initialise an empty database in the
# directory beneath the mount point, so Docker waits for the disk.
mkdir -p /etc/systemd/system/docker.service.d
cat > /etc/systemd/system/docker.service.d/provisa-control-db.conf <<'UNIT'
[Unit]
RequiresMountsFor=/var/lib/provisa-control-db
UNIT
systemctl daemon-reload
