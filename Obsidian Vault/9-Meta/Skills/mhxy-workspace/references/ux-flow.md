# 从交互稿做到提测

用户只和主会话说话。看稿、定结构、认控件、分模块由 Claude 判断；脚本只做容易漏、容易错的核对和换算。

```
策划文案 + 交互稿 → 需求、验收标准 → 界面 → 界面工程提交并关联 SVN → 代码 → 验收 → HT 同样走一遍，只做和 PC 的差异 → 提测
```

| 步骤 | 做法 | 做完要过的检查 |
| --- | --- | --- |
| 拆稿、需求 | [ux-doc.md](ux-doc.md) | `ux_need.py` |
| 验收标准 | [ux-accept.md](ux-accept.md)「生成」 | `ux_accept.py build` |
| 界面 | [ux-prefab.md](ux-prefab.md) | `ux_verify.py` |
| 界面工程提交、关联 SVN | ux-prefab.md「提交并关联 SVN」 | `ux_sync.py check` |
| 代码 | [engineering-principles.md](engineering-principles.md)，技能库的 `mh-ui-code-guide` | `code-review.md` |
| 验收 | ux-accept.md「执行」「样式检查」 | 全部有结论 |

- **停下来给用户确认三次**：需求和标准写完（一起给，附界面清单、疑问、模块划分）、界面做完、自测通过。中间只在要改公共代码或缺来源时问，一次一个，带推荐答案。确认后 `ux_accept.py build --lock` 锁定标准。
- **分给子代理**：每步交给一个 Claude 子代理，主会话不读那一步的说明，只交代：说明文件的路径、输入、能改哪些文件、要过哪个检查、有疑问写回来不自己定。结果由主会话重跑检查确认。
- **能同时做的一起派**：需求和标准互不看对方，两边才能互相查出漏读；代码按不改同一个文件的模块拆，公共部分先做，拆不开就不拆。用界面编辑器的一次只派一个，编辑器只有一个。
- **HT 在 PC 验收确认后开始**，沿用 PC 的需求、代码和控件名。HT 需求确认时运行 `ux_need.py --page HT --confirm`，以后 PC 再改，检查会列出要复核的 HT 条目。
- **进度**记在 `<项目>/.mhxy-workspace/figma/<文件 key>/进度.md`：输入在哪、模块和文件划分、哪步做完、用户确认的原话。换会话从这里接着做。
