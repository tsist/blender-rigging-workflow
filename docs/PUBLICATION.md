# 公开分发、原始快照与复现

下方原始记录对应 v0.40.1。当前 RC 与 Linux 候选的构建和验收身份见文末；请勿将两代归档混用。

当前发布版与插件内部版本均为 **0.40.1**。该版本基于 0.40.0-r3，仅更新包版本、工作台版本显示和既有受限驱动策略的 Blender 5.3.0 兼容。项目作者代码以 GPL-3.0-or-later 发布。

## v003 公开源码

从仓库主分支取得 [CLI 源码和适用范围](../cli-v003/README.md)。相关 Python、项目 CUDA 源码与技能纳入源码清单。CUDA 编译产物由使用者在本机生成。已有 0.40.1 标签和已验插件 ZIP 仍可用于安装角色工作台。

## 原始字节与本机路径

183 个运行文件及运行时清单与本版验收包逐文件一致。运行包原有的验收文档保留 0.40.0-r3 当时的完整绑定验证。当前发行状态使用仓库根 README 和 PUBLICATION.json。

八个声明文件包含原测试机路径默认值或来源路径，PUBLICATION.json记录其路径名单与整个文件的SHA。它们不包含角色数据、原始审计正文、账号凭据或密钥。运行时可编辑的CLI／MMD／OpenCC路径须由使用者明确选择；来源路径不代表可访问公共资产。没有把私有模板、定位图谱、角色、字体、纹理或样本动作加入发布。

打包只接受DISTRIBUTION-FILES.json登记的公开文件；未登记文件明确拒绝，runtime、日志和缓存等本地输出不收集。登记文件仍检查已识别的本机路径及密钥形态，不能替代人工内容复核。只有八个明确列出、与已审文件逐字节一致的路径文件可保留；运行payload的每个文件都须与固定清单一致。这不是允许任意新路径或跳过来源检查。

## 第三方资源

唯一PMX资源是未经修改的Uka骨架／IK参考，CC BY 4.0，固定上游commit与SHA；署名、上游使用指引和许可说明在资源侧车中。没有纹理，不是完整视觉模型。其CC BY许可不被项目GPL替代。

pycpd为MIT，原许可证随文件保留。MMD Tools／OpenCC／Blender／blenderctl为外部运行依赖，不随源码打包，不自动安装。详见根与运行包的第三方声明。

## 复现打包

在干净 checkout 中运行 `python -B scripts/build_release.py`，可生成源码、技能、Windows RC 源码重建包及独立命名的 Linux 候选与 SHA256SUMS。Windows RC 源码包逐件核验 298 个成员，不把旧元数据中的计数或旧归档 SHA 当成它的发行证明。

可选 `--accepted-addon <原始 ZIP>` 只接受上游 v0.40.1 的精确归档：核对该旧包的 SHA、内嵌清单及全部 183 个成员后，**以原发行名额外复制**。原始 ZIP 不在源码树里；命令不自动下载。它不会代替或被重命名为 RC。输出使用新的空目录。

源码 CI 核对固定清单、禁止内容、归档完整性与下述文件名测试。它不启动Blender，不代替本机GUI／角色验收。`scripts/smoke_blender.py`与`scripts/smoke_addon_archive.py`可在独立factory-startup Blender执行有限注册检查；禁止打开用户当前工程或把注册成功称作制作质量通过。

本次更新沿用公开预发布流程。未替换用户日常安装，不包含新的收费调用、资产上传或服务自动配置。

## Linux XPBD 候选与 Windows 验收快照

普通构建额外生成单独命名的 `-linux-xpbd-candidate.zip`，其中仅原生库发现逻辑和内嵌清单与 Windows 基线不同。Linux 使用者安装此包；可选原生库须在本机另行编译，源码包不包含二进制。裸源码的内嵌清单保存 Windows 历史记录，不能作为 Linux 包的清单。

Windows RC 源码依 `PUBLICATION.json.runtime_snapshot.files`（298 项）逐件核验；该节遗留摘要、计数字段保留历史原貌，不用来标认新归档。`historical_accepted_addon` 明确指向原始 v0.40.1 标签、183 件成员及其摘要。`linux_xpbd_candidate` 单独固定 Linux 桥接文件和候选清单摘要。源码 CI 明确运行两个文件名回归测试，不启动 Blender、不认证 Windows 主机或角色物理质量。
