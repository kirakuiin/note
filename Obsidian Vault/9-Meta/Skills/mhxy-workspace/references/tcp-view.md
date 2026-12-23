# TCP 预览（tcp_view.py）

看 TCP 长什么样、key 点在哪、多层特效按 key 点叠起来是否对齐时用本脚本，不走 openforge 的 `resource_info`／`resource_preview`（它写死去 `H:\engine_xyq\...` 找 `tcp_core.dll`，本机没有就用不了）。只读，不改资源；改 key 点、png 转 tcp 见 `TCP资源工具链速查.md`。

## 依赖

- 解码用引擎工具库 `tcp_core.dll`（64 位，同目录的依赖库要一起在）。查找顺序：`--dll` → 环境变量 `MHXY_TCP_CORE_DLL` → `P:\pencil_res\client_tool\resconverter\tcp_core.dll` → `H:\engine_xyq\...\RelWithDebInfo\tcp_core.dll`。`--dll` 给了但文件不存在直接报错，不回退。都找不到时报错说明去哪拿，不要自己手解 TCP 二进制。
- 脚本本身只用标准库（PNG 编码、叠加自己实现），64 位 Python 即可。
- 中文路径脚本会先复制到纯 ASCII 临时名再交给 dll，直接传原路径。

## 命令

```powershell
$tv = "C:/Users/wangzhuowei/note/Obsidian Vault/9-Meta/Skills/mhxy-workspace/scripts/tcp_view.py"
python -X utf8 -B $tv info  <a.tcp> [<b.tcp> ...]                    # 头信息 + 每帧 key 点（frame_keys[方向][帧] = [w, h, kx, ky]）
python -X utf8 -B $tv render <a.tcp> ... [--frames 2,5] [--dir 0]   # 每个文件每帧一张 PNG，红叉为 key 点
python -X utf8 -B $tv stack <下层.tcp> <上层.tcp> [--frames 1,4,7]  # 参数顺序 = 从下到上，按 key 点叠加，各帧横排成一张
python -X utf8 -B $tv sheet "<下.tcp>+<上.tcp>" <c.tcp> ...         # 多组横排对比；一组内用 + 连接表示叠加
```

- `--frames`：`mid`（默认，中间帧）、`all`、`2,5`、`3-6`。超出帧数报错；空帧（无像素）跳过并在输出里标 `"empty": true`。
- 输出默认在 `<--root>/.mhxy-workspace/reports/tcp_view/<时间>/`（`--root` 默认当前目录），`--out` 可指定。stdout 是 JSON：PNG 路径、每格从左到右对应的文件和帧、画布上的 key 点坐标、各层尺寸与 key 点。
- 图里不写文字标签：每格是什么以 JSON 的顺序为准；要发给别人时在说明里写清楚。
- 看图用 Read 打开 PNG；给用户看用 SendUserFile。

## 判读要点

- 红叉是该帧的 key 点，也就是挂到父对象（受击者／施法者）挂点上的那个点。
- 挂点各玩法不同，先确认代码怎么挂再判断 key 点对不对。例如施法特效挂施法者脚底（`gameplay/war/war_comp_perform.py` 的 `相对底部`），新攻击特效挂受击者「中心」（`mgl/com_war.py` 位置码 6／7，引擎为脚底往上 key 点高度的 1/3）。
- 判断多层是否对齐用 `stack`：资源本身对齐了，游戏里仍错开时，再查代码给每层加的随机偏移、`被父覆盖` 遮挡等运行期因素。
