@echo off
cd /d D:\Virtualenv\andynor\Scripts
call activate.bat
cd /d D:\GitHub\andynor

pip install -r requirements.txt && ^
python manage.py makemigrations && ^
python manage.py migrate

cmd /k
