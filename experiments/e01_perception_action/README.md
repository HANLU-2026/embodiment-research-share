# E01 本地感知与执行解耦原型

家庭 AI 实体化研究线的软件实验，与 SENVEXA 无关。没有真实机器人、没有真实传感器。

## 结论

- 认知层、技能层、安全层、触觉输入、模拟机器人可以分开替换，闭环已跑通：17/17 个场景通过。
- 官方 LingBot-Touch-Tiny 权重已在 CPU 上断网推理成功。每个 16 帧窗口约 0.8 秒（4 线程），只能做旁路分析，不能进安全回路。
- 官方发布的只有触觉表征，没有"接触 / 受力"输出。接触判断是本原型自写的阈值规则，未标定。
- **模拟结果不证明真实接触检测有效，也不证明家庭环境安全。**

## 三类证据，不可混用

| 日志中的 `evidence` | 含义 | 本次结果 |
| --- | --- | --- |
| `official_model_inference` | 官方代码 + 官方权重 | 20 段官方录制样本全部推理成功；适配器输出与官方 CLI 逐位相同 |
| `official_recorded_sample` | 官方仓库附带的录制触觉数据，无接触标签 | 仅作模型输入 |
| `simulated_sensor` / `simulated_robot` | 本原型编造的触觉数值和运动学 | 全部 17 个场景 |
| `self_built_logic` | 自写的技能、阈值、安全规则 | 全部安全结论都属于此类 |
| `untrained_architecture_only` | 官方代码 + 随机权重，仅用于查管线（`--untrained`） | 不计入成果 |

## 运行

需要 Python 3.10+。以下命令都在本目录执行。

```bash
python -m pip install -r requirements.txt
```

跑全部场景（约半分钟），日志写入 `runs/`：

```bash
python -m e01 demo
```

用独立进程充当认知层（每行一个 JSON，可换成任何语言或模型）：

```bash
python -m e01 brain "python examples/external_brain.py"
```

作为 MCP 服务供 Agent 调用（stdio）：

```bash
python -m e01 mcp
```

测试：

```bash
python -m unittest discover -s tests -t .
```

真实模型推理（可选）。先取官方源码与公开权重，并校验 SHA-256：

```bash
./fetch_upstream.sh upstream
```

```bash
python -m pip install torch==2.11.0 numpy==2.4.4
```

```bash
python tools/lingbot_tiny_cpu.py --repo upstream/lingbot-touch --bundle upstream/lingbot-touch-tiny --out tiny.json
```

权重不存在时该工具输出 `BLOCKED` 并以代码 3 退出。设置 `UNITREE_ROBOTSKILLS_DIR`、`LINGBOT_TOUCH_DIR`、`LINGBOT_TINY_BUNDLE` 后，测试会额外比对官方 stub（另需 `opencv-python`）和官方 CLI；缺少时跳过。

## 结构

```text
认知层 cognition.py / mcp_server.py   只能提出技能名和参数，看状态和结果
  └ 技能层 skills.py                  move, turn, reach_until_contact, retract；只提出设定点
      └ 安全层 safety.py              唯一持有机器人写入口；独立 100 Hz 线程
          ├ 触觉输入 tactile.py       换传感器只需实现 read()
          └ 模拟机器人 robot.py       命令格式同官方 rt/whole_body_sdk
旁路：touch_encoder.py                官方模型，只写日志，不参与安全判断
全程：events.py                       JSONL，序号连续，每条带 evidence
```

复用官方的部分：`move`/`turn`/`stop`/`get_status` 的 MCP 名称和参数、参数守门函数（原样复制，见 `third_party/`）、全身控制命令格式、关节与速度限位、1 秒指令超时行为、LingBot 的 XHand 触觉格式。同一个 MCP 客户端可以不改代码驱动官方离线 stub 和本原型（`tests/test_mcp.py`）。

## 安全行为

| 情况 | 反应 | 需人工复位 |
| --- | --- | --- |
| 取消 / 动作超时 | 原地保持 | 否 |
| 未知技能、非法参数、触觉未就绪、已有动作在执行 | 拒绝 | 否 |
| 设定点越限、非有限数、形状错误 | 拒绝并结束动作 | 否 |
| 意外接触、受力过大 | 停止，沿刚走过的无接触路径后退至多约 0.2 rad | 是 |
| 运动中触觉丢失、NaN、超量程 | 停止并保持，不盲动 | 是 |
| 机器人状态丢失、过热、技能卡死、控制代码异常 | 停止并保持 | 是 |
| 认知层卡死或连续 3 次无效输出 | 取消动作，结束会话 | 否 |

复位只有 `kernel.operator_reset()`，认知层接口和 MCP 都没有暴露。

## 实测

环境：云端 4 核 Xeon 2.1 GHz，非实时 Linux。原始数据在 `results/`，场景数据为单次运行。

| 项目 | 结果 |
| --- | --- |
| 场景 | 17/17 |
| 自动化测试 | 18/18（内核 14、MCP 3、官方模型比对 1） |
| 变异检查 | 故意破坏 6 处安全规则，6 处都被测试抓到 |
| 取消到零速度命令 | 9 ms |
| 触觉丢失到安全停止 | 101–112 ms（判定阈值 100 ms） |
| NaN / 尖峰到安全停止 | 10–20 ms |
| 控制循环最大间隔 | 16.7 ms（目标 10 ms） |
| Tiny 推理，每窗 16 帧，4 线程 | 中位 809 ms，最大 1021 ms |
| Tiny 与控制环同跑时的最大控制间隔 | 14.1 ms |

这些时间只描述本软件在模拟中的反应，不含真实总线、驱动器和制动延迟。

## 已知缺口

1. **传感器持续输出看似正常的零值时检测不到。** `dead_sensor_known_gap` 场景演示了手臂已压入障碍而无人察觉，只有行程上限兜底。真实系统需要自检或第二路信号（如关节电流）。
2. 只有一个模拟接触点，没有动力学、平衡、摩擦、碰撞几何和人体模型。
3. 所有触觉阈值都是模拟值，未对应牛顿。
4. 安全层与技能层是同一 Python 进程内的两个线程。上真机前安全层必须移到独立进程或控制器，并配硬件急停。
5. 模拟机器人提供理想底盘位姿，官方 `LowState` 没有这一项。

官方源码核验见 [UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md)。
