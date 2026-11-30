@echo off
rem pgvector Windows 编译（D80）：MSVC + PGSDK 指向本地 binaries 发行版
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
cd /d E:\hanhai\tools\pg-install\pgvector-master
set PGROOT=E:\hanhai\tools\pgsql
nmake /F Makefile.win
if errorlevel 1 exit /b 1
nmake /F Makefile.win install
