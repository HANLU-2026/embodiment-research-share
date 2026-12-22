# 官方仓库核验（2026-12-22）

标注"源码"的结论来自阅读代码，未在真机验证；标注"实测"的在本次云端环境执行过。

| | [unitree_robotskills](https://github.com/unitreerobotics/unitree_robotskills/tree/13d95d396d62ca1df440970013661214411f1860) | [unifolm-decoupled-wbt](https://github.com/unitreerobotics/unifolm-decoupled-wbt/tree/f52d2842bf04096f1f071c135e820daf7de52c28) | [lingbot-touch](https://github.com/robbyant/lingbot-touch/tree/dec8025b212e7099b235cc2ef13a4921a7e59545) |
| --- | --- | --- | --- |
| 代码许可 | Apache-2.0；部分技能附带的第三方组件各有许可 | Apache-2.0；XR 演示含 BSD-3 来源，ONNX Runtime 为 MIT | Apache-2.0；部分代码源自 Meta（MIT） |
| 模型许可 | 仓库不含神经网络权重，依赖外部大模型 | 自带两个 ONNX 策略，未见单独的模型许可，按仓库 Apache-2.0 | Tiny 权重 Apache-2.0，公开 |
| 主要依赖 | 每个技能独立；导航为 mcp、numpy、OpenCV、pyzmq 等，真机另需 unitree_sdk2_python | C++17、unitree_sdk2 (DDS)、Eigen 等；XR 演示用 Python 3.10 | Python 3.12、torch 2.11.0、numpy 2.4.4 |
| 无硬件运行 | 有离线 stub。实测：导航技能 328 + 12 项测试通过 | 需自行编译 unitree_mujoco，未做。实测：两个 ONNX 都能在 CPU 加载，其中 waist 对全零输入单步约 0.05 ms | 实测：断网 CPU 推理成功 |
| 外部认知接入 | 好：Agent 读 `SKILL.md`，经 MCP / CLI / HTTP 调用，可换模型 | 中：向 DDS 主题 `rt/whole_body_sdk` 发 JSON，仅低层设定点 | 不适用：只输出表征 |
| 网络依赖 | 控制在本地；认知默认用云端模型 API，可换本地模型 | 本机或局域网 DDS，无云依赖 | 取得权重后无 |
| 触觉 | 代码和文档中未检索到触觉接口 | 无 | 三类触觉模态；无接触/受力输出头 |

## 状态反馈与中断

**robotskills（导航技能）**

- 工具返回 `done / cancelled / timeout / blocked`，另有里程、激光和序列状态。`get_odometry` 是命令积分，不是测量值。
- 有 0.5 秒底层指令看门狗和 8 秒序列看门狗（`src/navi_agent/config.py:98,158`）。
- **`stop` 可能抢不断 `move`。** 工具以同步函数注册（`navi_mcp_server.py:1394,1414,1479`）。用同样的注册方式和 mcp 1.30.0 做最小复现（实测），`stop` 等到 3 秒的 `move` 返回后才执行。没有在官方真机服务上测；`submit_sequence` 立即返回，不受此影响。本原型改用工作线程，`stop` 可即时抢占。
- 官方文档写明：UI 停止按钮只停模型推理，不会调用机器人的 `stop`；软件停止不能替代硬件急停。

**decoupled-wbt（均为源码结论）**

- **停发指令不等于停住。** 外部指令中断 1 秒后，手臂会用 2 秒移回默认姿态，底盘改听遥控器（`Subscription.h:65`、`State_RLBase.cpp:171`）。手臂正接触物体时，这是一次非预期运动。因此本原型的安全层一直发布保持指令。
- 底盘速度、腰部和高度有限幅；外部 `arm_q` 未见关节限位、有限数或长度检查（`g1_sub.h:83`、`State_RLBase.cpp:385`），且指令间插值只有 10 ms（`State_RLBase.h:94`）。检查必须由发送方完成。
- 遥控 `L2+B` 或状态丢失会转入阻尼。但离开 decouple 状态时先执行一段 2 秒的阻塞循环，之后才进入阻尼（`CtrlFSM.h:78`、`State_RLBase.cpp:488-515`），循环内未见发布调用。真机影响需向官方确认或在仿真中验证，不应把它当作即时急停。
- 外部指令没有编号和回执，只能从 `rt/lowstate` 间接判断是否执行。

**lingbot-touch**

- 纯离线编码器，输入形状、有限性、量程检查严格，没有流式接口、超时或中断机制。
- README 称下载需要有权限的账号；实测 HuggingFace 上 Tiny 为 `gated: false`，可匿名下载，未使用任何账号。文件 SHA-256 与 HuggingFace 公布值一致。
- 官方测试：不需要权重的部分通过；CLI、模态和发布测试在只有 Tiny 时 20 项通过、1 项因缺 Small 权重失败。`test_inference.py` 强制要求 Small，未跑。

## 另外两个入口

- [Nature Sensors 论文](https://www.nature.com/articles/s44460-026-00097-1)（EmArm，全臂软触觉皮肤与感知—动作闭环）：**只读到摘要**，正文付费。摘要支持"触觉直接进入本地闭环"的方向；代码需向作者索取。
- [Melexis MLX90901](https://www.melexis.com/de/product/MLX90901/standard-magnetic-tactile-sensor-module)：官网有人机验证，**未读到原页**，也没有绕过。二手报道（仅读到检索摘要；[Electronics For You](https://www.electronicsforu.com/news/fingertip-module-gives-humanoids-a-sense-of-touch)、[RoboticsTomorrow](https://www.roboticstomorrow.com/content.php?post=27374)）称其为 I²C 指尖模块，法向 15 N、切向 4 N。触点数和寄存器未知，所以没有写驱动；接入时只需实现 `TactileSource.read()`，但其数据不能直接当作 XHand 120 点布局喂给模型。
