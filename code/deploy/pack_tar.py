"""离线包打包：pack_tar.py <输出.tar.gz> <构建目录>
将构建目录内容（app/ wheels/ install.sh）打成 tar.gz 并打印条目数。"""
import os
import sys
import tarfile

out, build = sys.argv[1], sys.argv[2]
with tarfile.open(out, "w:gz") as t:
    for f in sorted(os.listdir(build)):
        t.add(os.path.join(build, f), f)
with tarfile.open(out) as t:  # 复读校验完整性
    n = len(t.getnames())
print("tar entries:", n)
