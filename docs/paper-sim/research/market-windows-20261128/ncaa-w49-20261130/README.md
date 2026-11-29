# W49 首日 NCAA 篮球市场身份

11 月 30 日 UTC 的已发布独立赛程有男篮 4 场、女篮 11 场。11 月 29 日 15:48 UTC，运行目录列有男篮 4 场、女篮 10 场，按原规则分别能对应赛历 3 场、7 场。耶鲁女篮对 Western Connecticut State 一场当时只在独立赛历看见。次周男篮总分母 362 场，女篮 347 场。[独立赛程及原件索引](../schedule-2026-W49-preweek.json)

当时还没有对应赛历的四个市场，逐一按运行目录内既有的根事件号查询。15:51 UTC 收到的四份 Gamma 原文都有正在接受报价的同场胜负合约，双方各有一个具名选项和独立 token。根事件所属联赛、两队所属联赛、双方顺序、开赛时间、市场 slug 和逐市场编号均已核实。四个合约的结算来源均指向 NCAA 首页。另于 15:53 UTC 依既有 ESPN 比赛编号核对各场赛前详情，球队号码和主客与已封存的赛历一致。附件保留相关原始字段、条款文字、时间、完整响应哈希和已封存赛历回执。四份新增 Gamma 与 ESPN 详情的整包哈希记录在读取时，附件内含所用字段摘录。[逐场根事件、合约和赛历证据](identity-evidence.json)

| 开赛 UTC | 比赛 | Gamma 根事件 / 胜负市场 | ESPN 比赛 | 跨来源差异与处置 |
| --- | --- | --- | --- | --- |
| 01:00 | Grand Canyon / Incarnate Word，男篮 | 1392207 / 7058057 | 401911348 | 对手全名一致。主队在市场叫 Grand Canyon Antelopes，ESPN 写 Grand Canyon Lopes。两个来源均有各自球队编号，缺少将两个昵称对应到同一编号的独立证据。 |
| 23:00 | Chattanooga / King，女篮 | 1399785 / 7085879 | 401928195 | 主队全名一致。市场写 King University Tornado，ESPN 写 King (TN) Tornado。已核同一开赛时刻，仍缺将这两种学校写法对应的独立证据。 |
| 23:00 | American / Washington Adventist，女篮 | 1399788 / 7085883 | 401919468 | 主队在市场叫 American Eagles。ESPN 同一个球队编号同时提供校名缩写 American、昵称 Eagles 和全名 American University Eagles。客队 Washington Adventist Shock 两边全名一致。已登记这一个校名对应。 |
| 23:00 | Alabama State / Auburn Montgomery，女篮 | 1399790 / 7085888 | 401918613 | 市场主队昵称 Hornets、客队昵称 Warhawks，ESPN 分别写 Lady Hornets、Senators。场馆与相同时间可由 ESPN 单侧核对，两组称谓均缺少独立对应。 |

登记从 2026 年 11 月 29 日 16:00 UTC 起适用于之后到窗的采集。原名称本来就能精确匹配且 ESPN 编号相符时，继续沿用原匹配方法。新拼写要求 Gamma 女篮球队编号是 181037、全名确为 American Eagles，ESPN 同一编号 44 的赛历同时列校名 American 和全名 American University Eagles。另一个球队、主客顺序、开赛时刻、同联赛唯一性均照原入口校验，冲突的球队编号或来源排除。赛历须在采集时已收到。只有这场在首日冻结清单的前向回放中新增匹配。

男篮合约的规则对两方分别写明获胜时结算到哪一选项。三场女篮的文本都缺少这两条逐队结算句，球队身份的对应本身不能确认合约满足胜负条款要求。首日实际各窗口完整数要由自然采集回执给出。

11 月 29 日 16:10:11 UTC，现有研究定时器的检出更新为 `ca81ed19`。16:11:08 至 16:11:12 的下一次自然运行中，欧洲研究和足篮盘口采集分别退出 0，均产生业务输出。更新的赛历文件已与 Git 核对。[部署提交、文件哈希和自然运行回执](deployment.json)
