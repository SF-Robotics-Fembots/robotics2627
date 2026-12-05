# robotics2627
Geneseas' main repository for the 26-27 season

## Bottomside service

On the Raspberry Pi, install the bottomside systemd unit after the repository is
available at `/home/geneseas/robotics2627`:

```sh
sudo cp /home/geneseas/robotics2627/bottomside_runfiles/robotics2627.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now robotics2627.service
```

The service starts at boot and restarts the bottomside launcher after a failure.
It runs as root because `startup.sh` reloads the `uvcvideo` kernel module. Check
its status with `sudo systemctl status robotics2627.service` and view logs with
`sudo journalctl -u robotics2627.service -f`.
