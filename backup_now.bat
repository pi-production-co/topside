@echo off
rem Makes a backup of the CRM database. Run by hand or by Windows Task Scheduler.
cd /d "%~dp0"
if not exist backups mkdir backups
echo [%date% %time%] backup starting >> backups\backup.log
".venv\Scripts\python.exe" manage.py backup_db >> backups\backup.log 2>&1
if errorlevel 1 (echo [%date% %time%] BACKUP FAILED >> backups\backup.log) else (echo [%date% %time%] backup finished >> backups\backup.log)
