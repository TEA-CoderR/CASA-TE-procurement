@echo off
chcp 65001 >nul
setlocal
rem 两人协作开发的一次性设置（docs\协作开发.md 第 1 节）。在 Windows 上双击运行，做一次就好。
cd /d "%~dp0.."
set "MAIN=%CD%"
for %%I in ("%MAIN%\..") do set "DESK=%%~fI"
echo 发布文件夹：%MAIN%
echo.
git fetch origin || goto :err
rem 1. git 记录对上 GitHub 的 main（文件内容本来就一样）；和 main 不一样的地方先存进 stash，不会丢
git reset --mixed origin/main || goto :err
git stash push -m "建开发文件夹前和 main 不一样的地方" || goto :err
git branch --set-upstream-to=origin/main main >nul 2>&1
git config extensions.worktreeConfig true || goto :err
rem 2. 两个开发文件夹
call :make A dev-a || goto :err
call :make B dev-b || goto :err
echo.
git worktree list
echo.
echo 完成。A 用 %DESK%\CASATE-dev-A，B 用 %DESK%\CASATE-dev-B，这个文件夹只用来发布。
pause
exit /b 0

:make
set "WT=%DESK%\CASATE-dev-%1"
if exist "%WT%\.git" (
  echo %WT% 已经有了，跳过
  exit /b 0
)
git worktree add -B %2 "%WT%" origin/%2 || exit /b 1
git -C "%WT%" branch --set-upstream-to=origin/%2 %2 || exit /b 1
git -C "%WT%" config --worktree user.name "%1"
if exist "%MAIN%\settings.json" copy /y "%MAIN%\settings.json" "%WT%\settings.json" >nul
echo 建好了：%WT%（分支 %2）
exit /b 0

:err
echo.
echo 出错了，上面是 git 的提示。文件夹里的文件没有删，和 main 不一样的地方在 git stash 里。
pause
exit /b 1
