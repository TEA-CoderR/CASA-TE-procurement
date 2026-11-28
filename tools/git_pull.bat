@echo off
chcp 65001 >nul
rem 双击：把这个开发文件夹更新成 GitHub 上自己分支的最新版本（云端 Claude 推上去以后用）
cd /d "%~dp0.."
git branch --show-current
git pull --ff-only
echo.
pause
