#!/usr/bin/env bash
# D103 · GPU 生产环境就位脚本（在 8×BW1000 交付机上跑，需先装好 DTK）
# 产出：hanhai-vllm-dtk 镜像 + llama.cpp HIP 版二进制 + 本机卡拓扑报告
set -xe
exec > /tmp/dtk-setup.log 2>&1
date
echo "== [0] DTK 探测（版本/卡数/HIP 可见性）=="
which dtk 2>/dev/null || ls /opt/dtk 2>/dev/null || echo "DTK 未装：先装海光提供的 DTK"
rocm-smi || hy-smi || echo "卡监控命令未找到（不同 DTK 版本叫法不同）"
echo $HIP_VISIBLE_DEVICES
echo "== [1] llama.cpp HIP 版（embed/rerank/VL 回退用）=="
git clone --depth 1 https://gitcode.com/gh_mirrors/ll/llama.cpp /tmp/llama
cd /tmp/llama
# DTK 工具链变量按现场 DTK 安装路径设置（下面两行是常见位置，现场校正）
export HIP_PATH=${HIP_PATH:-/opt/dtk}
export PATH=$HIP_PATH/bin:$PATH
cmake -B build -DGGML_HIP=ON -DAMDGPU_TARGETS=gfx1030 \
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TOOLS=ON -DLLAMA_CURL=OFF
cmake --build build --target llama-server -j"$(nproc)"
build/bin/llama-server --version
echo "LLAMA_HIP_OK（把 build/bin/* 拷入 hanhai-engines 镜像 /opt/llama/）"
echo "== [2] vLLM DTK 版镜像 =="
# 海光 DTK 生态的 vLLM 获取方式二选一（现场确认哪种可用）：
#   a) 海光提供的 vllm-dtk 轮子/源码分支（随 DTK 安装包或海光仓库）
#   b) 官方 vLLM 源码 + DTK 编译（成功率取决于 DTK 对 torch 的适配深度）
# 镜像底座用海光 DTK 容器基础镜像（装 DTK 时附带的 docker 基础镜像名现场确认）
echo "TODO_ON_SITE：按海光文档装入 vllm-dtk 后 build -t hanhai-vllm-dtk ."
date
echo DTK_SETUP_DONE
