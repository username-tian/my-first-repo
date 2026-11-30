# -*- coding: utf-8 -*-
"""离线生成坐席授权 license（F9，D97）——交付/商务侧工具，不进服务包。

用法：python make_license.py <部署机指纹> <坐席数> <节点数> <有效天数>
指纹从部署机 GET /api/license 的 fingerprint 字段现场读取后线下提供。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "code", "server"))
from hanhai_server.licensing import make_license  # noqa: E402

if len(sys.argv) != 5:
    print(__doc__)
    sys.exit(1)
print(make_license(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])))
