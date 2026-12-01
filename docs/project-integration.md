# 项目接入协议（版本 1）

工作台负责快照、GPU 队列、进程和缓存。训练项目负责实际训练与指标输出。项目文件 `workbench.project.json` 与代码一起进入所选版本的快照，不存放 SSH 凭据。

## 最小配置

完整可执行示例位于 [examples/minimal](../examples/minimal/)。它使用普通 Python 脚本与 CPU 运算，不依赖训练框架，不要求 `train.py`，输出任意 `loss`、`accuracy` 指标。通过工作台提交仍占用其 GPU 队列分配的卡；要先在本地直接验证输出，可运行：

```bash
python3 examples/minimal/experiment.py --output /tmp/workbench-example-run --steps 8 --rate 0.1
```

请使用不存在的新输出目录。

```json
{
  "version": 1,
  "command": ["{python}", "experiment.py", "--output", "{run_dir}"],
  "parameters": [
    {"name": "steps", "type": "integer", "default": 8, "flag": "--steps"},
    {"name": "learning_rate", "type": "number", "default": 0.1, "flag": "--rate"}
  ],
  "environment": {"PYTHONUNBUFFERED": "1"}
}
```

`command` 为非空 argv 数组，逐项执行，不通过 shell。不要把整条命令写成一个字符串，也不要依靠 `~`、`$HOME`、管道等 shell 展开；需要的路径应先确定为绝对路径。工作目录为代码快照。普通命令、模块入口或项目自己的多卡启动器均可使用：

```json
{"command": ["{python}", "-m", "torch.distributed.run", "--standalone", "--nproc-per-node={gpu_count}", "trainer.py", "--output", "{run_dir}"]}
```

上例只是可选启动器，工作台本身不依赖它。多卡训练项目必须声明正确的多进程命令；仅分配多张卡不会自动增加进程。

## 参数与占位符

| 字段 | 含义 |
| --- | --- |
| `parameters` | 显式参数数组；推荐使用，不导入训练模块 |
| `name` | 参数原始名称，JSON 与编辑区使用 |
| `type` | `integer`、`number`、`boolean`、`string` 或 `number_or_choice`（数字／字符串选项混合） |
| `default` | 源码实际默认值；缺省表示没有默认值 |
| `flag` | 实际 CLI 选项，例如 `--rate` |
| `choices` | 可选的允许值数组 |
| `action` | `store`（默认）、`store_true` 或 `store_false` |
| `help`、`group` | 可选显示说明与参数分组 |
| `constraints` | 可选数字约束，例如 `{"min": 1, "max": 100}` |
| `controlled_parameters` | 由命令固定提供的字段，不出现在可编辑参数中 |
| `runtime.workers_parameter` | 可选：明确声明哪个整数参数控制 GPU 数量；缺省不将数据加载 workers 当作卡数 |
| `environment` | 传给训练进程的字符串环境变量对象，不应包含私密令牌 |

命令与环境变量值支持 `{python}`（项目／全局训练 Python）、`{project_dir}`（快照）、`{run_dir}`（新实验目录）、`{gpu_count}`、`{gpu_ids}`、`{parameter_file}`。分配的卡默认通过 `CUDA_VISIBLE_DEVICES` 指定；其他设备运行时由 Agent 设置其真实可见性变量，设备清单可通过运行时 `remote_gpu_probe` 扩展，见 [云端环境接入](../skills/experiment-workbench-setup/references/cloud-environments.md)。源码中的物理编号不能代替进程内的逻辑 GPU 编号。

项目登记配置中的 `config.environment` 按变量覆盖上述接入环境，实验与 `task run --project P` 都在解释器启动前应用它，因此动态库搜索路径无需在程序中重新执行解释器。整个 `config.environment` 为 `null` 或空对象表示不覆盖；单个变量必须是字符串，允许空字符串。`project schema P --json` 的顶层 `environment` 展示合并后的模板，`config` 仍保留原始登记值。若设置了 `config.integration`，它替代源码中的接入声明。

一次性任务继承云端进程环境，然后应用接入环境、`config.environment`，最后应用可重复的 `task run --env KEY=VALUE` 字面量覆盖。任务环境只展开 `{python}`、`{project_dir}`（登记目录）、`{run_dir}`（任务目录）；训练专用占位符会在启动前报错，可通过 `--env` 为该变量提供具体值。环境值不进行 shell 展开，`AI_EXP_TASK_*` 由任务工具管理，不能覆盖。项目没有声明的库路径不会凭解释器路径猜测，须明确配置。首次提交确定的环境随该任务执行保留，原 ID 的重连不会重读声明或重跑。

工作台把编辑区参数追加为 CLI 选项。`null` 不传，布尔开关按 `action` 处理。名称与实际选项无需一致。没有参数也可以声明 `"parameters": []`。

JSON 配置项目使用 `"parameter_style": "json"`，并在命令里放 `{parameter_file}`，例如 `["{python}", "fit.py", "--config", "{parameter_file}", "--output", "{run_dir}"]`；该文件保存提交的参数对象，CLI 参数不追加。参数编辑支持标量及显式声明的逐层数值列表，不支持任意嵌套配置编辑；复杂配置可由项目包装脚本合并。协议中的 training/runtime 是分组名；原项目若使用这些同名字段，可用明确的编辑区别名和实际 flag／原生字段映射。指标横轴字段也应与普通指标区分，必要时保留来源名并使用 metrics/ 前缀别名。

可选 argparse 发现：不提供 `parameters` 时，以 `entrypoint`（默认 `train.py`）和 `parser_function`（默认 `build_parser`）探测解析器。只适用于独立、可抽取的解析器；若解析器依赖框架导入、动态配置或辅助函数，应显式声明参数。不要通过执行训练入口获得参数。

### 单值与逐层列表

项目可为数值参数声明 `layerwise`，编辑区会在名称旁显示 `list` 徽章。单值仍合法；列表必须恰好包含层数参数指定的项，每项沿用参数的数值类型、单位与范围检查。示例：

```json
{
  "name": "learning_rate",
  "type": "number",
  "default": 0.001,
  "flag": "--learning-rate",
  "constraints": {"exclusive_min": 0},
  "layerwise": {"length_field": "num_layers", "element_type": "number"}
}
```

`num_layers` 也必须在项目参数中声明。编辑区可输入 `[0.001,0.002,0.003]`；CLI 模式将列表作为一个 JSON argv 项传入，训练项目必须自行实现列表解析与逐层计算。声明元数据不会自动为训练代码增加逐层能力。JSON 配置模式保留数组。

可选 `layerwise` 字段：`discriminator` 指定模型类型参数名，`backbones` 限定支持的类型；`length_defaults` 在层数为 0 时给出按类型选择的实际层数；`allow_inf` 允许字符串 `"inf"` 表示正无穷。没有对应算法支持时不要声明。argparse 探测使用 action 的 `workbench_layerwise` 属性声明同一结构。

如同一层还存在多个独立成员，可额外声明 `"attractor_count_field": "num_attractors"`（放在 `layerwise` 内），数量参数也必须声明。此时标量广播到全部成员；一维列表长度优先匹配所有层的成员数 K，否则匹配层数 L，L=K 时按 K 解释。二维列表明确表示层×成员，外层长度为 1 或 L，每行长度为 1 或对应层的 K。例如 `[[64,128]]` 在所有层复用同一组维度，`[[64],[128]]` 表示两层各自统一使用不同维度。不同层的 K 可由数量参数的逐层列表指定。只对声明此字段的参数启用二维规则；输入、JSON 导入导出及提交均保留嵌套数组，不根据维度列表修改 K。

旧参数可通过新字段的 `aliases` 兼容，例如 `[{"key":"old_width","nonzero_precedence":true}]`：旧非零值优先，冲突会警告，规范化结果写入新字段；历史原文件不改写。只有需要保留该旧优先级的项目才应设置 `nonzero_precedence`。argparse 对应 `workbench_aliases`，废弃入口可设置 `workbench_hidden=true`，隐藏不会自动删除训练项目的旧配置兼容逻辑。

### 本地参数量与自动参数预览

项目可声明 `"preview": "workbench.preview.json"`，也可将下列对象直接放在 `preview` 中。工作台随参数定义一次读取纯 JSON，编辑时在 Mac／手机本地计算，不向 SSH 发起计算请求。缓存的参数定义仍可用于预览。没有公式、不支持的配置或输入无效时显示 `参数量 —`，不会沿用旧数值。

```json
{
  "version": 1,
  "automatic": {
    "hidden_width": {"sentinel": 0, "value": ["*", 4, ["param", "width"]]},
    "warmup_tokens": {"sentinel": null, "value": ["floor", ["*", 0.01, ["param", "max_tokens"]]]}
  },
  "variables": {
    "block": ["*", ["param", "width"], ["layer", "hidden_width"]]
  },
  "parameter_count": ["sum_layers", ["param", "layers"], ["var", "block"]]
}
```

上例要求训练项目本身将 `hidden_width=0` 解释为 `4×width`、将 `warmup_tokens=null` 解释为训练预算 `max_tokens` 的 1%；预览不会修改提交值或替训练代码实现自动规则。自动标记仅支持有限数字或 `null`，字段定义应允许对应标记值。编辑区展示自动解析的数值；填写具体数值／列表后保持手动值，“恢复自动”写回标记。保存参数组或载入缓存时仍保留标记，使依赖参数变化后继续自动计算。可选的 `trainable_parameter_count` 使用相同表达式语法，声明后额外显示“可训练”参数量；它应与实际 `requires_grad=True` 的去重参数数一致。未声明时保持原显示。`parameter_count` 必须是实际模型去重后的参数总数，包含 embedding、bias、归一化和共享权重；公式应与真实模型构建结果做对照测试。不支持的模型类型可返回 `null`。

如参数在特定模式下还需换算实际值，可声明 `"derived": {"hidden_width": {"when": true, "layers": ["param", "layers"], "value": ["layer", "hidden_width"]}}`。每个规则的 `when` 控制是否展示，`layers` 指定层数，`value` 按层计算；相同结果合并为单值，不同结果显示列表；`value` 也可返回数值数组，结果递归合并相同项。它只在参数下方补充“实际值”，不修改编辑值、参数组或提交值；可复用 `variables` 和下列运算。

表达式是数字、字符串、布尔、`null` 或 `[运算名, 参数…]`；字符串均为字面值，不执行 JavaScript。支持：

- `param`、`raw`、`layer`：读取编辑值，缺失时取源码默认值；可用第二个参数声明缺省值。`param` 解析自动标记，`raw` 保留原值；`layer` 在 `sum_layers` 内逐层读取单值／等长列表，并解析每层的自动标记。
- `attractor`：在成员循环中读取声明了 `attractor_count_field` 的参数，按上述 K/L 规则选择当前层、当前成员；可用第二个参数声明缺省值，并逐单元解析自动标记。
- `sum_groups`：`["sum_groups", 数量, 分组键表达式, 组值表达式]` 在当前层按有限数值／字符串／布尔键稳定分组，对每组首个成员计算组值并求和；组值中 `["group_size"]` 返回该组成员数。`attractor_values`：`["attractor_values", 数量, 数值表达式]` 返回当前层各成员的数值数组，可用于 `derived.value`。这些循环保留当前层上下文，受计算预算限制。
- `var`：引用 `variables`；在当前层及成员环境求值。`sum_layers`：先给出层数表达式，再给出求和表达式。
- `+`、`-`、`*`、`/`、`%`、`pow`、`min`、`max`、`floor`、`ceil`、`round`、`sqrt`；`round` 使用与 Python 一致的半值取偶规则。
- `==`、`!=`、`<`、`<=`、`>`、`>=`、`and`、`or`、`not`、`if`；`if` 只计算选中的分支。
- `selected`：判断多选参数是否包含指定选项，兼容选项数组、逗号分隔字符串及旧的 `true`／`false` 全选标记。

文件必须位于代码目录内，不接受绝对路径、父目录跳转或指向目录外的链接；限制为 256 KiB。表达式大小、循环引用与计算次数均有限制。它只负责预览，不能替代启动时的项目参数校验。

## 标准输出文件

实验目录为 `{run_dir}`。训练程序应自行建立它；工作台避免提前建立目录，兼容要求新目录的程序。

- `args.json`：训练程序可保存实际参数；未生成时，工作台保存提交参数。已有文件不覆盖。
- `metrics.jsonl`：每行一个 JSON 对象，每次采样后及时 flush。
- `train.log`：项目可自行写入。工作台实时采集 stdout/stderr 到尝试日志，退出后保留 `launch.log`；若没有 `train.log`，将尝试日志复制为它。
- `run.json`：工作台运行身份、阶段与退出状态。
- `matrix.json` 是可选的结果矩阵快照。将分数与所属任务、模型、参数、学习率、seed、顺序及来源一并写入；用临时文件原子替换。历史同步后，Matrix 可离线显示各注册主机的结果。单份上限 2 MiB。[格式与示例](../skills/ai-exp-app/references/results.md#result-matrix)

指标例子：

```json
{"step": 1, "elapsed_s": 0.5, "metrics": {"loss": 2.4, "accuracy": 0.3}}
{"step": 2, "tokens_seen": 1000000, "elapsed_s": 1.0, "metrics": {"loss": 1.8, "accuracy": 0.5}}
```

数值字段可位于顶层或 `metrics` 对象内。横轴使用 `step`、`tokens_seen` 或 `elapsed_s`；不要伪造训练 token 数以满足图表。缺失指标只跳过该实验对应曲线；非有限值和损坏行会警告。退出码 0 表示任务完成，不要求特定的结束日志文字。

已有 CSV／其他 JSONL 可用 [接入 SKILL](../skills/experiment-workbench-setup/SKILL.md) 的转换脚本生成新的标准目录。转换应保留原始文件并记录字段映射。当前不直接解析任意 TensorBoard、W&B 或二进制指标存储。

## 严格续跑

由接入 Agent 检查项目已有的 checkpoint 保存、加载和训练循环，判断其能否完整恢复。已有严格续跑实现应复用其校验，或由 Agent 根据真实格式编写验证器。尚未声明 `resume` 仅表示接入未完成，不代表项目不支持；工作台暂不启动未经校验的续跑，也不自动反序列化未知文件。Agent 配置项目验证器后即可启用：

```json
{
  "resume": {
    "checkpoint": "latest.pt",
    "flag": "--resume",
    "validator": ["{python}", "verify_checkpoint.py", "--checkpoint", "{checkpoint}", "--request", "{request}"]
  }
}
```

`checkpoint` 是实验目录内的相对文件路径，固定副本保留原扩展名。多文件／目录格式由 Agent 接入包装：原子生成完整状态归档，校验所有成员和身份，再在独立暂存目录中恢复为原生格式；不能仅固定一个指针而让其余分片继续变化。`flag` 只在续跑时追加；也可提供 `resume.command`，其 argv 包含 `{resume}`，用于与普通启动完全不同的续跑命令。普通 command 不能含未设置的 `{resume}`。

验证器在可信项目目录运行，不访问 GPU。它读取 `{request}` JSON：`phase` 为 `preview` 或 `validate`。提交校验还包含新任务的 `training`、`runtime.gpu_count`、`snapshot` 和 `checkpoint_path`。必须检查代码／数据／配置兼容性及完整状态，并将唯一的 JSON 写到 stdout（其他日志写 stderr），成功退出：

```json
{
  "strict": true,
  "compatible": true,
  "verified_state": {"model": true, "optimizer": true, "scheduler": true, "rng": true, "data_position": true},
  "training": {"steps": 1000, "learning_rate": 0.001},
  "runtime": {"gpu_count": 1},
  "tokens_seen": 1000000,
  "errors": []
}
```

这些布尔值是验证器检查结果，不能无条件填写 `true`。不使用某项状态的训练也应明确验证其缺省行为能精确恢复。可通过 `required_state` 增加 scaler 或 tokenizer 等检查。工作台还核对原训练参数与 GPU 数量，检查复制前后 checkpoint 身份，并为新任务固定其副本；验证器本身负责格式、内容与代码／数据身份的可靠性。仅保存权重、猜测缺失状态、允许学习率或卡数变化，都不能声明为严格续跑。

外部已有实验的严格续跑同样依赖项目验证器；不要求由工作台生成原 checkpoint。接入工具不会替训练程序补造缺失状态。

项目的条件选项 `choices_when` 可声明 `allow_on_resume: true`，允许已验证的严格续跑保留历史组合。新建实验仍受当前条件选项限制；续跑仅豁免条件选项，不豁免参数类型、基础选项或 checkpoint 一致性检查。此上下文由工作台的有效续跑凭据提供，客户端传入普通布尔值不能启用。

## 同卡数物理 GPU 迁移

`run reconfigure R --gpu-ids 3` 由工作台重启同一实验到指定物理 GPU；它不改变卡数、训练参数或输出目录。GPU 编排与项目名称、框架无关，但进程内存不能仅靠修改环境变量搬到另一张卡。工作台先核验恢复能力，再停止原进程；没有恢复方式的项目会在停机前拒绝。

已有严格续跑项目可直接使用 `resume` 验证器，验证结果还须返回可靠的 checkpoint `step` 或 `tokens_seen`。工作台在停止前固定独立检查点，并在退出后再次校验；若退出时保存损坏，停止前的副本仍保留。恢复以完整检查点为准，尚未保存的尾段可能重算，普通 SIGTERM 不代表训练程序已经保存最后一步。卡数和训练参数变化仍不属于严格续跑。

增量评估等以结果文件保存进度的项目可声明：

```json
{
  "reconfigure": {
    "restart": true,
    "validator": ["{python}", "{project_dir}/verify_relocation.py", "{request}"]
  }
}
```

验证器由可信项目提供，使用项目环境但隐藏 GPU。它接收 JSON 文件：`phase`（`preview` 或 `validate`）、`run_dir`、`training`、`runtime`（`gpu_count` 和目标 `gpu_ids`）、`project_dir`、`snapshot`、`source_attempt_id` 和可选 `operation_id`。标准输出只返回一个 JSON：

```json
{
  "compatible": true,
  "preserves_progress": true,
  "mode": "restart",
  "progress": {"completed_samples": 120}
}
```

以上必须由实际文件验证得出：例如模型、输入数据和协议身份一致，已保存样本可校验，启动命令会跳过并保留这些结果，不会清空原目录。不能以固定返回 true 代替验证。预检必须只读；清理不完整尾行等恢复动作只能由新进程在原进程组完全退出后进行。验证器会在停机前、退出后分别执行。

当项目指标的 `elapsed_s` 确定从每次进程启动重新计时，可声明 `reconfigure.elapsed_clock: "attempt"`，或由恢复验证器返回同名字段。工作台记录每次执行的累计偏移，并统一供实时/历史曲线使用；无法核验时不伪造耗时，step/token 轨迹仍保留。累计耗时不包含停机等待。

默认使用原代码快照；显式 `--refresh-code` 才从同一登记项目建立新快照。原快照和每次执行的 GPU、恢复位置仍保留。`ready` 仅表示新执行进程身份已经建立，实际进度增加和结果完整性需结合项目输出验收。操作进度持久保存，同请求 ID 重试不会再次启动；目标卡会被预留，恢复优先于普通队列。

## 代码目录与排除规则

快照不按 data、runs 或 checkpoints 这样的通用目录名推断它们是产物；这些目录可能包含真正的代码。Agent 应检查实际结构，在项目 API 的 config.exclusions 中声明需要排除的相对路径模式，例如 ["artifacts", "artifacts/**"]。工作树与 Git 版本都会应用同样的排除规则；数据、环境和大型产物通常放在代码目录外。不要排除共享源码或配置目录。

参数由旧布尔值改成枚举时，可以声明 `value_aliases`（`from`、`to`、可选的 `resume_to`）。普通导入/校验使用 `to`，严格续跑使用 `resume_to`（缺省仍为 `to`），以保留旧轨迹。`choices_when.allow_on_resume` 可让续跑展示兼容选项、普通编辑只展示当前选项。别名只转换编辑区参数，不改历史缓存或原始 args。

参数量预览中的 `['layer_index']` 返回当前层的1基索引，仅能在层循环上下文使用。例如在完整 `sum_layers` 循环内按层号屏蔽末N层，可保留原始逐层参数数组的长度，避免截短循环后数组长度校验失败。

参数字段可选 `visible_when: {"field":"adapter","values":["eva"]}` 控制编辑区条件显示。仅影响显示，隐藏字段仍保留原值、参与校验和参数组保存。


### 弹性 GPU 副本评估

支持独立单卡副本的程序可声明 `runtime.gpu_allocation: "elastic"`。此时 `runtime.gpu_count` / CLI `--gpu-count` 是上限：至少一张空闲卡即可启动，卡号无需连续。已有队列任务调度后，剩余空闲卡可分配给运行中的弹性任务；暂停队列同时暂停增卡。固定卡数项目行为不变，不能同时声明 `workers_parameter`。

启动时 `CUDA_VISIBLE_DEVICES` 是初始分配；`AI_EXP_GPU_LIMIT` 是上限，`AI_EXP_GPU_ALLOCATION_FILE` 指向本 attempt 的原子 JSON 文件（`run_id`, `attempt_id`, `gpu_ids`），`AI_EXP_ATTEMPT_ID` 用于核对身份。程序只能为该文件中新增加的已分配物理卡启动独立子进程，不应自行扫描抢占 GPU。分配只增加、不撤回，任务退出后释放。调度器先持久保留资源再发布分配文件；应用必须自行实现热增副本，不适用于固定 world size 的分布式训练。

### 通用进度与剩余时间（`progress.json` 与零配置 ETA）

工作台内置 **4 级自动降级 ETA 引擎**，新接入任何训练或评测任务**无需修改工作台源码**即可获得剩余时间估算：

1. **统一进度协议 `{run_dir}/progress.json`（推荐，精准全程 ETA）**：程序按临时文件原子替换写入（不超过 64 KiB），支持三种简洁写法（可混用 `label`、`updated_at`、`attempt_id: $AI_EXP_ATTEMPT_ID`、`scope: "run"|"phase"`）：
   ```json
   {"attempt_id": "...", "done": 320, "total": 1000, "unit": "step"}
   ```
   ```json
   {"attempt_id": "...", "stages": [
     {"name": "train", "weight": 0.8, "done": 100, "total": 100},
     {"name": "eval",  "weight": 0.2, "done": 3,   "total": 15}
   ]}
   ```
   ```json
   {"attempt_id": "...", "eta_seconds": 1420, "label": "阶段 3/5"}
   ```
   - `done >= total` 或 `"finished": true` 时显示「收尾中」。
   - 若同时提供 `elapsed_s` 或 `rate`（项/秒），工作台优先使用；否则结合 `attempt_started_at` 自动推算速率。
2. **通用 `metrics.jsonl` + `args.json` 自动推断（零配置）**：除 `max_tokens`/`tokens_seen` 外，自动识别 `step`（`max_steps`/`total_steps`/`steps`）、`epoch`（`epochs`/`num_train_epochs`）、`sample`（`total_samples`/`max_samples`）；缺少 `elapsed_s` 时自动退回到 `timestamp` 或 wall-clock。
3. **零配置日志探测**：无需额外配置文件，自动解析 `launch.log` / `train.log` 尾部的 `tqdm` 进度条、`ETA:`/`remaining:` 以及 `Step X/Y`、`Epoch X/Y` 等常见输出，标注为「本阶段」。
4. **历史同类实验耗时先验**：若上述均无信号（如静默黑盒评测），自动取同项目近期已完成实验的中位耗时，显示为「约 Xm（历史参考）」。

### 多任务程序的阶段耗时（旧协议，兼容保留）

单次运行可以在产物目录写入 `tqdm-progress.json`。其中 `attempt_id` 使用当前 `AI_EXP_ATTEMPT_ID`，`stages` 是有序任务名。每完成一项，在 `metrics.jsonl` 记录从 1 开始的 `step` 和对应的 `task`。可选的 `bars` 以阶段编号和进度条总数映射环节名，`after_stages` 描述所有训练阶段后的工作。运行监控读取本次启动日志末尾的 tqdm 计数、局部剩余时间与日志时刻。局部计时只覆盖对应进度条，整项运行的 ETA 单独计算。

### Same-GPU train/eval

Projects that can write immutable stage snapshots can declare
`runtime.same_gpu_eval`. The default is asynchronous for fresh single-card
H100 runs; an explicit `serial` mode is available. See [the same-GPU runner
contract](same-gpu-eval.md). Use the existing start/queue/wait commands.
