# 知微 · InsightC OJ 成绩核算与判分规则

本文档整理自温州大学「知微 · InsightC」OJ 前端代码与 `/api/courses/{id}/score/`、`/api/courses/{id}/problem-sets/{ps_id}/` 真实接口数据，并已在课程 28 个作业/实验题集上完成 **28/28 零误差验算**。

---

## 1. 双截止时间机制

每个课程题集（作业 / 实验）存在两个独立的截止时间字段：

| API 字段 | 含义 | 对成绩的影响 |
| --- | --- | --- |
| `stats_deadline` | **按时完成统计截止时间** | 决定每道 AC 题目是否计入 `ontime_count`（按时完成数）和 `ontime_rate`（按时率），直接影响等级与 60 分以上的百分制得分 |
| `end_at` | **总提交截止时间** | 超过 `stats_deadline` 但未超过 `end_at` 仍可补交；补交计入 `ac_count`，但百分制补做封顶 60 分 |

> 可通过 `./oj_cli.py deadlines --course <COURSE_ID> --with-scheme` 或 `./oj_cli.py problem-set --course <COURSE_ID> --problem-set <PS_ID>` 查看任意题集的双截止时间与折算配置。

---

## 2. 平时作业 / 实验：百分制折算公式（`percent`）

前端说明原文（`course.percentHint`）：
> 「按 AC题数/总题数 抛物线换算（前期进度奖励更多）；截止后补做最高60分」

### 2.1 数学公式

记单题集总题数为 $N$，按时 AC 题数为 $A_{\text{on}}$，总 AC 题数（含补交）为 $A_{\text{all}}$：

$$r_{\text{on}} = \frac{A_{\text{on}}}{N}, \qquad r_{\text{all}} = \frac{A_{\text{all}}}{N}$$

定义开口向下的抛物线换算函数（$r \in [0, 1]$）：

$$f(r) = 100 \times \bigl(1 - (1 - r)^2\bigr) = 100 \times (2r - r^2)$$

结合 `stats_deadline` 截止后补做最高 60 分的规则，最终百分制得分：

$$\text{percent} = \operatorname{round}\Bigl(\max\bigl(f(r_{\text{on}}),\ \min(60,\ f(r_{\text{all}}))\bigr)\Bigr)$$

### 2.2 典型完成率与得分对照

| 完成率 $r$ | 抛物线得分 $f(r)$ | 四舍五入 `percent` |
| :---: | :---: | :---: |
| 10% | 19.0 | 19 |
| 25% | 43.75 | 44 |
| 36.8% | 60.0 | **60（及格点）** |
| 50% | 75.0 | **75** |
| 66.7% | 88.89 | 89 |
| 75% | 93.75 | 94 |
| 85% | 97.75 | 98 |
| 100% | 100.0 | 100 |

### 2.3 关键特性

1. **边际收益递减**：导数 $f'(r) = 200(1 - r)$。在 $r=0$ 处斜率为 $200$，而在 $r=0.8$ 处斜率仅剩 $40$——前期每做一题的涨分效率远高于后期。
2. **补做封顶效应**：
   - 若截止前按时得分 $f(r_{\text{on}}) < 60$（即按时完成率低于约 $36.8\%$），截止后补做可将 `percent` 提升至最高 **60 分**。
   - 若截止前按时得分已满足 $f(r_{\text{on}}) \ge 60$，截止后再补做**不会**继续提高 `percent`。

---

## 3. 平时作业 / 实验：等级制划分规则（`grade`）

等级（`S / A / B / C / D / E`）按**按时完成率 `ontime_rate`**（而非抛物线折算后的 `percent`）划分：

| 等级 | 判定条件 | 说明 |
| :---: | --- | --- |
| **S** | `ontime_rate = 100%` | 全部题目按时 AC |
| **A** | `85% ≤ ontime_rate < 100%` | 优秀 |
| **B** | `65% ≤ ontime_rate < 85%` | 良好 |
| **C** | `40% ≤ ontime_rate < 65%` | 中等 |
| **D** | `ontime_rate < 40%` 且 `ac_count ≥ 1` | 含按时低于 40% 或全部为补交但至少 AC 1 题 |
| **E** | `ac_count = 0` | 0 题未做 |

> **与百分制的分离现象**：例如某题集 25 题按时 AC 21 题（`ontime_rate = 84%`），抛物线百分制为 `97`，但因 `84% < 85%`，等级为 **B**；若按时 22 题（`88%`），则百分制 `99`、等级为 **A**。

---

## 4. 课程总评（`overall_percent`）

课程成绩总览接口（`GET /api/courses/{course_id}/score/`）返回的 `overall_percent` 为当前统计范围内所有作业/实验题集 `percent` 的算术平均值四舍五入：

$$\text{overall\_percent} = \operatorname{round}\left(\frac{1}{M} \sum_{i=1}^{M} \text{percent}_i\right)$$

其中 $M$ 为参与统计的题集数量。

---

## 5. 考试（`exam`）判分与折算规则

考试题集不使用抛物线公式，而是根据题集配置的 `score_convert_scheme` 与 `score_pass_raw` 进行原始分到百分制的折算（前端提示 `course.examConvertHint`：「按考试设置的折算方案与及格线计算（默认 300 分折合 60 分，满分折合 100 分）」）。

### 5.1 原始总分计算

- 考试通常采用 **OI 赛制**（按测试点得分累加），单题得分为该题各测试点通过分之和，整场考试原始总分 $S_{\text{raw}}$ 为各题最高/有效得分之和，记考试原始满分为 $S_{\max}$，及格线为 $P = \text{score\_pass\_raw}$（默认 $300$，具体以题集配置为准，如部分题集配置为 $450$）。

### 5.2 分段线性折算（`legacy_linear`）

当采用默认分段线性方案（原始分 $0 \to 0$、及格线 $P \to 60$、满分 $S_{\max} \to 100$）时：

$$S_{\text{converted}} = \begin{cases} \dfrac{S_{\text{raw}}}{P} \times 60, & 0 \le S_{\text{raw}} \le P \\[10pt] 60 + \dfrac{S_{\text{raw}} - P}{S_{\max} - P} \times 40, & P < S_{\text{raw}} \le S_{\max} \end{cases}$$

> 注：若某场考试无题目（非标准配置），前端提示 `course.examNonStdHint`（「该考试暂无题目，无法计算折算分」）；具体某场考试的 `score_convert_scheme` 与 `score_pass_raw` 需以 `GET /api/courses/{course_id}/problem-sets/{ps_id}/` 返回值为准。

---

## 6. 相关 CLI 查询命令

```bash
# 查看个人课程成绩总览（总评、各题集等级/百分制/AC率/按时率/stats_deadline）
./oj_cli.py score --course <COURSE_ID> --mine

# 查看单个题集的双截止时间与折算参数
./oj_cli.py problem-set --course <COURSE_ID> --problem-set <PS_ID>

# 批量查看课程所有题集的双截止时间与折算参数
./oj_cli.py deadlines --course <COURSE_ID> --with-scheme
```
