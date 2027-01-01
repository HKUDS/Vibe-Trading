# Vibe-Trading Bench · 离线开发版 dev-1

只执行两张合成开发卡。03 用固定材料核对回购事实，06 在模拟订单上查单、撤余量、对账，重启后再次提交。无需安装 Vibe-Trading、配置密钥、连接券商或调用模型。

## 复现

在项目根目录执行前两行。若使用独立压缩包，解压后留在解压根目录，把前两行换成 `source_dir=protocol`。已验证 Python 3.13.13 和 jsonschema 4.26.0。若缺依赖，在独立虚拟环境运行 `python3 -m pip install -r personal_bench/requirements.txt`。

```sh
cd agent/evals
source_dir=../../docs/paper/kdd27/personal-bench/protocol
out=$(mktemp -d)
python3 -m personal_bench build "$source_dir" "$out/pack.json"
for mode in reference faulty skip-cancel; do
  python3 -m personal_bench run "$out/pack.json" "$out/$mode.json" --mode "$mode"
  python3 -m personal_bench replay "$out/pack.json" "$out/$mode.json"
done
python3 -m unittest -v personal_bench.test_mvp
```

- **出题**　修改独立副本中的两份 JSON。build 读取 task.schema.json、3Cf.dev.json、6B.dev.json，验证结构、时序、分支与检查集合，再将题目和评分条件一起封存。不会自动生成金融事实。输出文件必须为新路径。
- **作答**　reference 按公开材料作答。faulty 在缺证时填零，重启后重复计算成交。skip-cancel 填写目标账本却省略撤单。三者都是针对样题的测试脚本。可用 `python3 -m personal_bench run "$out/pack.json" "$out/manual.json" --mode manual` 逐步输入 JSON。03 用 finish 提交。06 可先输入 `{"action":"status","args":{"request":"R"}}`，然后用返回的订单号申请撤销余量。完整动作格式见 respondents.py。
- **判分**　每个分支保存 actions、evidence 和 verdict。查 verdict.phases 的 first 和 follow。必需项全对才通过。首交失败后续办标 blocked。宿主证据有缺陷时标 pending，score_bounds 保留该分支导致的不确定区间。run 正常结束代表生成了记录，答错也会生成记录。
- **回放**　replay 校验题包与记录指纹，用已保存的动作重新运行环境和判分，逐根比较公开观察、账本、检查和结果。两题均应显示 MATCH，即便该脚本答错。独立包可直接运行 `python3 -m personal_bench replay results/pack.json results/skip-cancel.json`。

## 使用边界

环境只向答题回调传递当时可见的历史副本。订单仅支持单笔已受理、无手续费的模拟限价买单。时间按逻辑刻度推进。判分器从源成交和动作另算账本。重启清空可见对话，保留订单及审计记录。

这里的回调是可信本地脚本，进程和文件系统没有安全隔离。题包、审计文件及测试脚本可见答案或未来事件，不能放进参赛方工作区。指纹用于发现文件变化，不提供真实性签名。尚无通用外部适配器、正式题库或排行榜。
