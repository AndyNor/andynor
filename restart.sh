#!/bin/sh

# Installed as /etc/sudoers.d/django-services
# django ALL=(ALL) NOPASSWD: /usr/bin/systemctl restart gunicorn, /usr/bin/systemctl restart nginx, /usr/bin/systemctl status gunicorn, /usr/bin/systemctl status nginx
# Optional for a hard DB swap: /usr/bin/systemctl stop gunicorn, /usr/bin/systemctl start gunicorn
sudo systemctl restart gunicorn
sudo systemctl restart nginx
