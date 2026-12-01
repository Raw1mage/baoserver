#!/bin/bash

ADB="/mnt/d/Users/user/Projects/adb/adb.exe -s 192.168.50.64:9876"

echo "Starting backup..."

# 1. Pull config files
echo "Pulling config files..."
$ADB pull /system/build.prop backups/config/
$ADB shell ls /init*.rc | tr -d '\r' | while read -r file; do
    $ADB pull "$file" backups/config/
done
$ADB shell ls /fstab* | tr -d '\r' | while read -r file; do
    $ADB pull "$file" backups/config/
done
$ADB pull /system/etc/wifi/wpa_supplicant.conf backups/config/wpa_supplicant_system.conf
$ADB pull /data/misc/wifi/wpa_supplicant.conf backups/config/wpa_supplicant_data.conf

# 2. Pull APKs
echo "Pulling APKs..."
$ADB pull /system/app/xiaobaoTWSpeaker/ backups/apks/

# 3. Pull partitions
echo "Pulling partitions..."
for i in {1..16}; do
    echo "Pulling mmcblk0p$i..."
    $ADB pull /dev/block/mmcblk0p$i backups/partitions/
done

# 4. Generate sha256sum
echo "Generating sha256sums..."
cd backups
find . -type f -not -name "sha256sums.txt" -exec sha256sum {} + > sha256sums.txt
cd ..

echo "Backup complete."
