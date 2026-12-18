# L2L 研究室マッチング（Databricks Apps 版 v2）
# 企業の困りごと → 決まったルールで研究室12件に点数 → 選んだ研究室についてAIエージェントが判定・テーマ案・打診文
import os
import re
import json

import pandas as pd
import streamlit as st

st.set_page_config(page_title="L2L 研究室マッチング", layout="wide")

ENDPOINT = os.getenv("SERVING_ENDPOINT", "")
WAREHOUSE = os.getenv("DATABRICKS_WAREHOUSE_ID", "")
TABLE = os.getenv("LABS_TABLE", "workspace.default.l2l_labs")
HERE = os.path.dirname(os.path.abspath(__file__))
STAGE_MONTHS = ["1〜4か月目", "5〜8か月目", "9〜12か月目"]

# 選択肢と、それに関係する研究室（デモ用の決まったルール）
AREAS = {
    "品質のばらつき・不良": ["L04", "L01", "L06", "L03"],
    "設備の故障・停止": ["L02", "L09", "L05"],
    "検査・見落とし": ["L03", "L02"],
    "熟練技能の引き継ぎ": ["L12", "L04"],
    "表面処理・材料": ["L11", "L06"],
    "熱・温度": ["L08", "L01"],
    "作業の負担・安全": ["L12", "L05"],
    "電気代・省エネ": ["L10", "L08"],
    "記録・集計の手間": ["L07"],
    "生産計画・段取り": ["L07"],
}
GOALS = {
    "原因を突き止めたい": ["L01", "L02", "L04", "L06", "L08", "L09", "L11"],
    "故障の前ぶれを見つけたい": ["L02", "L09", "L01"],
    "自動で判定・自動化したい": ["L03", "L05", "L02"],
    "技能を若手に引き継ぎたい": ["L12", "L04"],
    "コスト・電気代を下げたい": ["L10", "L08", "L07"],
    "記録・集計を楽にしたい": ["L07"],
}
DATA = {
    "電流・電力のログ": ["L02", "L10", "L01"],
    "写真・画像": ["L03"],
    "温度・条件の記録": ["L08", "L11", "L01"],
    "音・振動": ["L09", "L01"],
    "紙の記録だけ": ["L07"],
    "まだない（これから測る）": ["L01", "L09"],
}
POINTS = dict(text=50, area=25, goal=15, data=10)
INDS = ["金属加工", "樹脂成形", "電子部品", "めっき・表面処理", "食品製造", "その他製造業"]
STARTS = ["来年4月（研究室の配属時期）", "来年10月", "時期は相談したい"]
PUBS = ["企業名を伏せれば、論文・学会で発表してよい", "すべて非公開にしたい", "相談して決めたい"]

PRESETS = {
    "溶接の品質がばらつく": dict(co="サンプル精機株式会社", ind="金属加工", area="東京都八王子市",
        txt="従業員40名の金属加工会社です。溶接の仕上がりが作業者によってばらつき、不良が月に数件出ています。一番うまいベテランが来年退職します。溶接中の電流や音のデータはまだ取れていません。品質を安定させて、若手に技術を引き継ぎたいです。",
        areas=["品質のばらつき・不良", "熟練技能の引き継ぎ"], goals=["原因を突き止めたい", "技能を若手に引き継ぎたい"], data=["まだない（これから測る）"]),
    "成形機が急に止まる": dict(co="サンプル樹脂工業株式会社", ind="樹脂成形", area="埼玉県川口市",
        txt="樹脂の射出成形機が年に数回、突然止まります。止まるたびにラインが半日止まり、納期に影響しています。モータの電流のログは1年分あります。故障の前ぶれを見つけて、計画的に部品を交換したいです。",
        areas=["設備の故障・停止"], goals=["故障の前ぶれを見つけたい"], data=["電流・電力のログ"]),
    "検査記録が紙のまま": dict(co="サンプル電子株式会社", ind="電子部品", area="神奈川県相模原市",
        txt="製品の検査結果を紙に書いていて、月末に事務員が手でExcelに入力して集計しています。入力に毎月2日かかります。記録を一覧で見られるようにして、集計を自動にしたいです。",
        areas=["記録・集計の手間"], goals=["記録・集計を楽にしたい"], data=["紙の記録だけ"]),
    "外観検査で見落としがある": dict(co="サンプル部品工業株式会社", ind="電子部品", area="東京都大田区",
        txt="部品の外観検査を、検査員が目視で行っています。1日に5,000個を見るため、夕方になると傷の見落としが増え、お客様からの返品が出ています。不良品の写真は300枚ほどあります。カメラで自動的に良品か不良品かを判定できるようにしたいです。",
        areas=["検査・見落とし", "品質のばらつき・不良"], goals=["自動で判定・自動化したい"], data=["写真・画像"]),
    "めっきがはがれる": dict(co="サンプル表面処理株式会社", ind="めっき・表面処理", area="東京都板橋区",
        txt="自動車部品のめっき加工をしています。冬になると、めっきがはがれる不良が増えます。薬液の温度や濃度は毎日記録していますが、どの条件が原因なのか分かっていません。原因を見つけて、不良を減らしたいです。",
        areas=["表面処理・材料", "品質のばらつき・不良"], goals=["原因を突き止めたい"], data=["温度・条件の記録"]),
    "乾燥炉で部品が反る": dict(co="サンプル塗装工業株式会社", ind="樹脂成形", area="埼玉県戸田市",
        txt="塗装した樹脂部品を乾燥炉で乾かしていますが、炉の中の場所によって温度にムラがあり、部品が反る不良が出ます。炉の温度は3か所でしか測っていません。炉の中の熱の流れを調べて反りの原因を突き止め、温度を均一にしたいです。",
        areas=["熱・温度", "品質のばらつき・不良"], goals=["原因を突き止めたい"], data=["温度・条件の記録"]),
    "運搬作業で腰を痛める": dict(co="サンプル機械株式会社", ind="その他製造業", area="東京都足立区",
        txt="重い部品を人が運ぶ作業が多く、作業負担が大きいため、腰を痛めて休む人が出ています。ベテランは体の使い方がうまく疲れにくいのですが、若手は同じようにできません。動きの違いを見つけて、負担の少ないやり方を若手に教えたいです。",
        areas=["作業の負担・安全", "熟練技能の引き継ぎ"], goals=["技能を若手に引き継ぎたい"], data=["まだない（これから測る）"]),
    "電気代が上がり続けている": dict(co="サンプル金属株式会社", ind="金属加工", area="神奈川県川崎市",
        txt="工場の電気代が2年で3割上がりました。コンプレッサーや空調など設備が多く、どこでどれだけ電気を使っているのか分かりません。設備ごとの電力を測ってムダを見つけ、電気代を減らしたいです。",
        areas=["電気代・省エネ"], goals=["コスト・電気代を下げたい"], data=["まだない（これから測る）"]),
}


# ---------- データ（Databricksの表。読めないときは同梱のCSV） ----------
@st.cache_data(ttl=600, show_spinner=False)
def load_labs():
    err = ""
    if WAREHOUSE:
        try:
            from databricks.sdk import WorkspaceClient
            w = WorkspaceClient()
            r = w.statement_execution.execute_statement(
                warehouse_id=WAREHOUSE, statement=f"SELECT * FROM {TABLE}", wait_timeout="30s")
            if r.result and r.result.data_array:
                cols = [c.name for c in r.manifest.schema.columns]
                return pd.DataFrame(r.result.data_array, columns=cols), f"Databricksの表（{TABLE}）", ""
            err = f"表の読み込み状態: {r.status.state if r.status else '不明'}"
        except Exception as e:  # noqa: BLE001
            err = str(e)[:300]
    return pd.read_csv(os.path.join(HERE, "labs.csv")), "アプリ同梱のCSV（labs.csv）", err


def labs_list(df):
    out = []
    for _, r in df.iterrows():
        out.append(dict(id=str(r["lab_id"]), name=str(r["lab_name"]), univ=str(r["university"]),
                        field=str(r["field"]), kw=[k for k in str(r["keywords"]).split(";") if k],
                        eq=str(r["equipment"]), intake=str(r["intake"]), rec=int(float(r["past_projects"]))))
    return out



def ask_llm(prompt):
    from databricks.sdk import WorkspaceClient
    from databricks.sdk.service.serving import ChatMessage, ChatMessageRole
    w = WorkspaceClient()
    r = w.serving_endpoints.query(name=ENDPOINT, max_tokens=2500, temperature=0.0,
                                  messages=[ChatMessage(role=ChatMessageRole.USER, content=prompt)])
    c = r.choices[0].message.content
    if isinstance(c, list):  # 思考つきモデルは部品のリストで返すことがある
        c = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in c)
    return c


def parse_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("JSONが見つかりません")
    return json.loads(m.group(0))



def local_analyze(F, labs):
    ss = [s.strip() for s in re.split(r"(?<=[。！？\n])", F["txt"]) if s.strip()]
    no_want = [s for s in ss if "たい" not in s]
    pick = lambda arr, pat: "".join(s for s in arr if re.search(pat, s))
    kaizen = len(re.findall(r"Excel|エクセル|紙|一覧|集計|入力|手で|転記", F["txt"]))
    kenkyu = len(re.findall(r"原因|前ぶれ|予兆|ばらつ|予測|最適|安定|判定|推定|見つけ|故障|品質|技術を引き継", F["txt"]))
    typ = "研究型" if kenkyu >= kaizen else "改善型"
    words = sorted({k for l in labs for k in l["kw"] if k in F["txt"]})
    return dict(
        sheet={"課題": pick(no_want, r"困|ばらつ|止ま|不良|負担|かかり|影響|退職|紙|手で") or (ss[0] if ss else ""),
               "今あるデータ": pick(no_want, r"データ|ログ|紙に|取れ|あります") or "未確認（ヒアリングで確認）",
               "目的": pick(ss, r"たい")},
        type=typ,
        type_reason=("原因の特定や予測など、まだ答えが分かっていない問いを含むため、卒論・修論のテーマにできる。"
                     if typ == "研究型" else "やり方は既に分かっていて、道具の導入で解決できるため、有償の技術インターンで対応する。"),
        keywords=words)


def local_plan(F, typ, lab):
    k = next((w for w in lab["kw"] if w in F["txt"]), lab["field"])
    if typ == "改善型":
        theme = dict(title=f"{k}の記録・集計の仕組みづくり（技術インターン）", stages=[
            dict(name="現状の把握", goal="今の記録の流れと手間を洗い出す", out="業務フロー図"),
            dict(name="仕組みの試作", goal="既存ツールで一覧・集計の仕組みを作る", out="試作ツール"),
            dict(name="定着", goal="社員が自分で使えるようにして引き継ぐ", out="操作マニュアル")],
            pub_company="検査結果・顧客名などはすべて非公開", pub_paper="研究テーマにはしないため、論文での公開はなし")
    else:
        theme = dict(title=f"{k}に関わる課題の要因分析と改善手法の研究（{lab['field']}）", stages=[
            dict(name="現状の把握", goal=f"現場で{k}に関わるデータを測り、ばらつきを数値で示す", out="計測計画書・データセット"),
            dict(name="原因の絞り込み", goal=f"{lab['field']}の手法で要因を分析し、主な原因を2〜3に絞る", out="分析レポート（中間評価）"),
            dict(name="改善策の試行", goal="改善策を試作して現場で効果を確かめ、社員に引き継ぐ", out="試作ツール・操作マニュアル")],
            pub_company="製品図面・不良率・顧客名などの生データは、企業向けの非公開報告書だけに載せる",
            pub_paper="企業名を伏せ、値を正規化したデータと分析手法は論文・学会で公開できる")
    email = (f"{lab['univ']} {lab['name']}\n先生\n\nLink 2 Lab（L2L）の担当です。突然のご連絡失礼いたします。\n\n"
             f"{F['area']}の{F['ind']}の企業（{F['co']}）から、技術課題のご相談をいただいています。\n"
             f"先生の研究室の{lab['field']}のご専門が合うと考え、共同研究のご相談をさせてください。\n\n"
             f"■ テーマ案：{theme['title']}\n■ 進め方：「{'」→「'.join(s['name'] for s in theme['stages'])}」の3段階。段階ごとに成果を確認し、続けるかを決めます\n"
             f"■ 研究費：1件150万円（企業から大学へ直接お支払い）\n■ 開始：{F['start']}\n■ 公開範囲：{theme['pub_paper']}\n\n"
             "契約書式や進捗の調整はL2Lが担当いたします。\n一度、15分ほどオンラインでお話を伺えませんでしょうか。\n\nLink 2 Lab")
    return theme, email




# ---------- 研究室の点数（決まったルール。AIは使わない） ----------
def score_labs(labs, F):
    out = []
    for l in labs:
        hit = [k for k in l["kw"] if len(k) >= 1 and k in F["txt"]]
        w = sum(2 if l["kw"].index(k) < 2 else 1 for k in hit)
        part = dict(text=min(POINTS["text"], round(POINTS["text"] * w / 4)))
        for key, table, sel in (("area", AREAS, F["areas"]), ("goal", GOALS, F["goals"]), ("data", DATA, F["data"])):
            n = sum(1 for s in sel if l["id"] in table.get(s, []))
            part[key] = round(POINTS[key] * n / len(sel)) if sel else 0
        out.append(dict(lab=l, hit=hit, part=part, total=sum(part.values())))
    out.sort(key=lambda x: (-x["total"], -x["lab"]["rec"]))
    return out


def short_theme(F, lab, hit):
    k = hit[0] if hit else "相談の"
    return f"{k}に関わる課題を、{lab['field']}の手法で調べて改善する（詳しくは下の5で作る）"


# ---------- AIエージェント（Databricksのサービングエンドポイント） ----------
def ai_analyze(F):
    p = f"""あなたはL2L（中小企業の技術課題を大学研究室の研究テーマにつなぐ会社）のマッチング担当です。
次の企業の相談を読み、ヒアリングシートに整理し、研究型か改善型かを判定してください。
判定の基準：
- 研究型＝原因がまだ分かっていない、データを新しく取って分析する必要がある、品質のばらつき・故障の予兆・熟練技能の数値化など、
  答えを見つけること自体が卒論・修論になる課題（例：溶接品質のばらつきの原因を調べる、故障の前ぶれを見つける）
- 改善型＝やり方は既に分かっていて、既存のツールの導入・紙の記録の電子化・集計の自動化などで済む課題（例：紙の検査記録をExcelで集計したい）
  → 研究にはせず、有償の技術インターンにする
迷ったときは、原因の分析や新しい手法が必要なら研究型にする。
会社:{F['co']} 業種:{F['ind']} 所在地:{F['area']}
困りごとの種類:{'、'.join(F['areas'])} 得たいこと:{'、'.join(F['goals'])} 今あるデータ:{'、'.join(F['data'])}
相談文:{F['txt'][:1500]}
次のJSONだけを返す:
{{"sheet":{{"課題":"","今あるデータ":"","目的":""}},"type":"研究型 or 改善型","type_reason":"1文"}}"""
    return parse_json(ask_llm(p))


def ai_write(F, sheet, typ, lab):
    info = dict(name=lab["name"], univ=lab["univ"], field=lab["field"], keywords=lab["kw"], equipment=lab["eq"], intake=lab["intake"])
    p = f"""あなたはL2Lのマッチング担当です。企業課題と、打診する研究室の情報から、
12か月・3段階のテーマ案（研究型: 現状の把握→原因の絞り込み→改善策の試行／改善型: 現状の把握→仕組みの試作→定着）と、
公開範囲（企業向けに非公開にするもの／大学が論文・学会で公開できるもの を、それぞれ具体的に1〜2文で。企業の公開の希望に従う）、
研究室の教員に宛てた丁寧な打診メール（300字程度）を作ってください。
メールの決まり：宛先は企業ではなく研究室の教員（書き出しは「〇〇大学 〇〇研究室 先生」）。差出人は Link 2 Lab（L2L）。
研究室ID（L01など）は書かない。年号は書かず、開始時期は開始希望をそのまま使う。
研究費1件150万円は企業から大学へ直接支払うこと、契約や進捗の調整はL2Lが担当することを書く。
判定:{typ}
ヒアリングシート:{json.dumps(sheet, ensure_ascii=False)}
会社:{F['co']} 業種:{F['ind']} 開始希望:{F['start']} 公開の希望:{F['pub']}
研究室:{json.dumps(info, ensure_ascii=False)}
次のJSONだけを返す:
{{"theme":{{"title":"","stages":[{{"name":"","goal":"","out":""}}],"pub_company":"","pub_paper":""}},"email":""}}"""
    return parse_json(ask_llm(p))


def make_plan(F, labs, lab, use_ai, log):
    res = dict(ai=False, lab=lab)
    a = None
    if use_ai:
        try:
            log("① AIが相談文を読み、課題を整理して、研究型か改善型かを判定しています…")
            a = ai_analyze(F)
            log(f"　判定：{a.get('type')}")
        except Exception as e:  # noqa: BLE001
            log(f"　AIの応答が得られなかったため、簡易版に切り替えます（{str(e)[:80]}）")
    if not a:
        a = local_analyze(F, labs)
    typ = "改善型" if "改善" in str(a.get("type", "")) else "研究型"
    log(f"② 研究室の表から「{lab['name']}」の専門・設備・受け入れ枠を読み込みました")
    t = e = None
    if use_ai:
        try:
            log("③ AIがテーマ案・公開範囲・打診文を作っています…")
            pl = ai_write(F, a.get("sheet", {}), typ, lab)
            if len(pl.get("theme", {}).get("stages", [])) != 3:
                raise ValueError("形式が足りません")
            t, e, res["ai"] = pl["theme"], str(pl.get("email", "")), True
        except Exception as ex:  # noqa: BLE001
            log(f"　AIの応答が得られなかったため、簡易版に切り替えます（{str(ex)[:80]}）")
    if t is None:
        t, e = local_plan(F, typ, lab)
        if F["pub"].startswith("すべて非公開"):
            t["pub_paper"] = "企業の希望により、論文・学会での公開はしない（研究室側と条件を相談する）"
    res.update(sheet=a.get("sheet", {}), type=typ, type_reason=str(a.get("type_reason", "")), theme=t, email=e)
    log("完了しました")
    return res


# ---------- 画面 ----------
df, source, load_err = load_labs()
LABS = labs_list(df)

with st.sidebar:
    st.subheader("動作の状態")
    st.write("研究室データ：", source)
    st.write("登録研究室：", f"{len(LABS)} 件")
    st.write("AIモデル：", ENDPOINT or "未設定（簡易版で動きます）")
    use_ai = st.toggle("AIエージェントを使う", value=bool(ENDPOINT), disabled=not ENDPOINT)
    if load_err:
        with st.expander("表が読めなかった理由"):
            st.code(load_err)
    with st.expander("研究室の一覧（Databricksの表）"):
        st.dataframe(df, hide_index=True)

st.title("L2L｜困りごとから始まる、研究室との出会い")
st.caption(f"登録された研究室{len(LABS)}件を対象とした発表用デモ。会社・相談文・研究室名・大学・設備・受け入れ枠はすべて架空です。")

with st.container(border=True):
    preset = st.selectbox("例（選ぶと下に入ります。どの項目も自由に変えられます）", list(PRESETS))
    P = PRESETS[preset]
    k = lambda n: f"{n}_{preset}"

    st.subheader("1. 会社について")
    c1, c2, c3 = st.columns(3)
    co = c1.text_input("会社名", P["co"], key=k("co"))
    ind = c2.selectbox("業種", INDS, index=INDS.index(P["ind"]), key=k("ind"))
    area = c3.text_input("所在地", P["area"], key=k("area"))

    st.subheader("2. 困っていること")
    txt = st.text_area("困っていること（自由に書く）", P["txt"], height=110, key=k("txt"))
    c1, c2 = st.columns(2)
    areas = c1.multiselect("困りごとの種類（3つまで）", list(AREAS), P["areas"], max_selections=3, key=k("areas"))
    data = c2.multiselect("今あるデータ（3つまで）", list(DATA), P["data"], max_selections=3, key=k("data"))

    st.subheader("3. 研究で得たいこと")
    goals = st.multiselect("得たいこと（3つまで）", list(GOALS), P["goals"], max_selections=3, key=k("goals"))

    st.subheader("4. 条件")
    c1, c2, c3 = st.columns(3)
    start = c1.selectbox("開始の希望", STARTS, key=k("start"))
    pub = c2.selectbox("論文・学会での公開", PUBS, key=k("pub"))
    c3.text_input("予算（1件・1年）", "300万円（研究費150万円＋L2L支援費150万円）", disabled=True, key=k("budget"))

    go = st.button("研究室を探す・条件を変えて再検索", type="primary")

F = dict(co=co, ind=ind, area=area, txt=txt, areas=areas, data=data, goals=goals, start=start, pub=pub)
if go:
    st.session_state["F"] = F
    st.session_state["ranked"] = [r for r in score_labs(LABS, F) if r["total"] > 0][:3] or score_labs(LABS, F)[:1]
    st.session_state.pop("plan", None)

ranked = st.session_state.get("ranked")
if ranked:
    F0 = st.session_state["F"]
    st.subheader(f"登録研究室 {len(LABS)} 件からの候補")
    st.caption("適合点はキーワード・選んだ項目の決まったルール（困りごとの文50、種類25、得たいこと15、データ10）です。"
               "共同研究が成立する確率ではありません。条件を変えたら上のボタンで再検索できます。")
    for r in ranked:
        l, pt = r["lab"], r["part"]
        with st.container(border=True):
            st.markdown(f"### {l['name']}　{r['total']}/100点")
            st.markdown(f"**大学・分野：** {l['univ']}／{l['field']}")
            st.markdown(f"**専門キーワード：** {'・'.join(l['kw'])}")
            st.markdown(f"**使える設備：** {l['eq']}")
            st.markdown(f"**受け入れ（架空デモ設定）：** {l['intake']}／過去の共同研究 {l['rec']}件")
            st.markdown(f"**相談との接点：** {'・'.join(r['hit']) if r['hit'] else '文章での一致なし・要確認'}")
            st.markdown(f"**研究テーマ案（簡易）：** {short_theme(F0, l, r['hit'])}")
            st.markdown(f"**内訳：** 困りごとの文 {pt['text']}点／困りごとの種類 {pt['area']}点／得たいこと {pt['goal']}点／今あるデータ {pt['data']}点")
            st.markdown("**受け入れの状況：** 未確認")
            st.caption("デモ上の架空の研究室です。実際の受け入れ意思・指導できるテーマは、L2Lの担当者が教員に確認します。")

    st.subheader("5. 研究室に打診する（AIエージェント）")
    names = [r["lab"]["name"] for r in ranked]
    pick = st.selectbox("打診する研究室", names, key="pick")
    lab = ranked[names.index(pick)]["lab"]
    if st.button("AIエージェントで判定・テーマ案・打診文を作る", type="primary"):
        with st.status("AIエージェントが作業中…", expanded=True) as status:
            st.session_state["plan"] = make_plan(F0, LABS, lab, use_ai, st.write)
            status.update(label="完了しました", state="complete", expanded=False)

    res = st.session_state.get("plan")
    if res:
        st.markdown(f"#### {res['lab']['name']} への打診案")
        for kk, v in res["sheet"].items():
            st.markdown(f"**{kk}：** {v or '—'}")
        box = st.success if res["type"] == "研究型" else st.warning
        box(f"**{res['type']}**　{res['type_reason']}" + ("" if res["type"] == "研究型" else "　→ 研究テーマにはせず、有償の技術インターンとして提案します"))
        t = res["theme"]
        st.markdown(f"**研究テーマ案：** {t.get('title', '')}")
        scols = st.columns(3)
        for i, (c, s) in enumerate(zip(scols, t.get("stages", []))):
            with c, st.container(border=True):
                st.caption(STAGE_MONTHS[i])
                st.markdown(f"**{i + 1}. {s.get('name', '')}**")
                st.write(s.get("goal", ""))
                st.caption("成果物：" + str(s.get("out", "")))
                st.markdown("支援費 50万円・研究費 50万円" if res["type"] == "研究型" else "費用は別途見積り")
        p1, p2 = st.columns(2)
        p1.markdown(f"**企業向け（非公開）：** {t.get('pub_company', '')}")
        p2.markdown(f"**大学向け（公開できる範囲）：** {t.get('pub_paper', '')}")
        st.markdown("**教員への打診文（下書き・送信はしません）**")
        st.text_area("打診文", res["email"], height=260, label_visibility="collapsed", key=f"mail_{res['lab']['id']}")
        st.caption(("AIエージェントで作成" if res.get("ai") else "簡易版（キーワード照合）で作成") + "／研究室データ：" + source)
