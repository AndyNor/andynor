#!/bin/sh
# 1. Navigate to project root
cd /home/django/django_project/andynor

# 2. Pull latest code
git fetch
git reset --hard origin/master

# 3. Use the Python 3.14 virtual environment path for all commands
VENV_PYTHON="/home/django/django_project/python3.14-env/bin/python"

# Upgrade pip quietly
$VENV_PYTHON -m pip install -q --upgrade pip

echo "--- Installing Requirements ---"
# We redirect output to a temporary file. If pip fails, we cat the file.
if ! $VENV_PYTHON -m pip install -r requirements.txt > /tmp/pip_error.log 2>&1; then
    echo "ERROR: Pip installation failed!"
    cat /tmp/pip_error.log
    exit 1
else
    echo "SUCCESS: Requirements updated (hidden output)."
fi

# Run Django commands using the venv python
$VENV_PYTHON manage.py makemigrations
$VENV_PYTHON manage.py migrate
$VENV_PYTHON manage.py collectstatic --noinput

# 4. Restart services with status feedback
echo "--- Restarting Gunicorn ---"
sudo systemctl restart gunicorn
if [ $? -eq 0 ]; then
    echo "SUCCESS: Gunicorn restarted."
    # Show the active status line specifically
    sudo systemctl status gunicorn | grep "Active:"
else
    echo "ERROR: Gunicorn failed to restart!"
fi

echo "--- Restarting Nginx ---"
sudo systemctl restart nginx
if [ $? -eq 0 ]; then
    echo "SUCCESS: Nginx restarted."
    sudo systemctl status nginx | grep "Active:"
else
    echo "ERROR: Nginx failed to restart!"
fi

# 5. Ensure scripts remain executable
chmod +x synch.sh
chmod +x restart.sh
chmod +x backup.sh
chmod +x start.sh

echo "--- DEPLOYMENT COMPLETE ---"