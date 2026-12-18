import hashlib
import json
import os
import re
import secrets

import pandas as pd
import streamlit as st
from databricks.sdk import WorkspaceClient

st.set_page_config(page_title="L2L マッチング", layout="wide")

# ============ UI テーマ(Databricks 風デザイン)============
st.markdown(
    """
<style>
    .stApp { background-color: #f3f5f8; }
    .block-container { padding-top: 2.2rem; padding-bottom: 3rem; max-width: 1250px; }
    h1 { color: #16202d; font-weight: 700; border-bottom: 3px solid #ff3621; padding-bottom: .4rem; }
    h2, h3, h4 { color: #16202d; font-weight: 650; }
    .stApp a { color: #2073d5; }
    div.stButton > button {
        background: #fff; color: #16202d; border: 1px solid #cfd6df; border-radius: 6px;
        font-weight: 600; box-shadow: 0 1px 2px rgba(16, 24, 40, .08);
    }
    div.stButton > button:hover { border-color: #2073d5; color: #2073d5; }
    div.stButton > button[kind="primary"] { background: #2073d5; border-color: #2073d5; color: #fff; }
    div.stButton > button[kind="primary"]:hover { background: #1a5fb0; color: #fff; }
    div[data-testid="stVerticalBlockBorderWrapper"] {
        border: 1px solid #dde3ea !important; border-radius: 10px !important; background: #fff;
        box-shadow: 0 1px 3px rgba(16, 24, 40, .07);
    }
    details[data-testid="stExpander"] { border: 1px solid #dde3ea; border-radius: 8px; background: #fff; }
    details[data-testid="stExpander"] > summary:hover { color: #2073d5; }
    div[data-testid="stChatInput"], div[data-testid="stChatInput"] textarea {
        border-radius: 8px; border: 1px solid #cfd6df;
    }
    section[data-testid="stSidebar"] { background: #16202d; border-right: 1px solid #0d141d; }
    section[data-testid="stSidebar"] p, section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] span, section[data-testid="stSidebar"] small { color: #d7dee8 !important; }
    section[data-testid="stSidebar"] button {
        background: transparent; color: #d7dee8; border: 1px solid #3a4a5c; border-radius: 6px;
    }
    section[data-testid="stSidebar"] button:hover { border-color: #ff8a70; color: #fff; }
    /* Databricks 風ナビ(テキストのみのボタンメニュー) */
    .nav-header {
        color: #8fa0b5 !important; font-size: .72rem; font-weight: 600;
        letter-spacing: .06em; text-transform: uppercase; display: block;
        padding: .2rem 0 .4rem .2rem;
    }
    section[data-testid="stSidebar"] div.stButton { width: 100%; }
    section[data-testid="stSidebar"] div.stButton button {
        display: block; width: 100%; text-align: left;
        background: transparent; color: #d7dee8; border: none; border-radius: 6px;
        font-weight: 500; box-shadow: none; padding: .45rem .8rem;
    }
    section[data-testid="stSidebar"] div.stButton button:hover {
        background: #223140; color: #fff; border: none; box-shadow: none;
    }
    section[data-testid="stSidebar"] div.stButton button[kind="primary"] {
        background: #2e3e52; color: #fff; font-weight: 600;
    }
    section[data-testid="stSidebar"] div.stButton button[kind="primary"]:hover {
        background: #2e3e52; color: #fff;
    }
    div[data-testid="stForm"] { border: 1px solid #dde3ea !important; border-radius: 10px; background: #fff; }
</style>
""",
    unsafe_allow_html=True,
)

# --- Databricks への接続(Apps 実行時は環境変数から自動取得)---
W = WorkspaceClient()
WAREHOUSE_ID = os.getenv("DATABRICKS_WAREHOUSE_ID", "f5dd5b2121a77791")  # app.yaml から設定


def run_query(sql: str, quiet: bool = False) -> pd.DataFrame:
    """SQL を実行して pandas DataFrame で返す(wait_timeout は 5〜50 秒の範囲で指定)。quiet=True なら失敗時にエラー表示しない。"""
    res = W.statement_execution.execute_statement(
        warehouse_id=WAREHOUSE_ID,
        statement=sql,
        wait_timeout="50s",
    )
    if res.status.error:
        if not quiet:
            st.error(f"SQL error: {getattr(res.status.error, 'message', None) or str(res.status.error)}")
        return pd.DataFrame()
    rows = (res.result.data_array or []) if res.result else []
    cols = [c.name for c in res.manifest.schema.columns]
    df = pd.DataFrame([list(r) for r in rows], columns=cols)
    for c in df.columns:
        converted = pd.to_numeric(df[c], errors="coerce")
        if not converted.isna().all():
            df[c] = converted
    return df


def escape(s) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def hash_password(password: str, salt: str) -> str:
    return hashlib.sha256((salt + password).encode()).hexdigest()


def goto(p):
    st.session_state["nav_target"] = p
    st.rerun()


def chat_allowed(company_id, kind) -> bool:
    """chat_settings に拒否設定がなければ True(デフォルト許可)。kind: 'employees' or 'students'"""
    df = run_query(f"SELECT allow_{kind} AS v FROM workspace.matching.chat_settings WHERE company_id = {int(company_id)}")
    if df.empty:
        return True
    return str(df.iloc[0]["v"]).lower() == "true"


def _tag_any(lab_text, tag_dict, selected):
    """選択タグのうち1つでも研究室のテキストと一致すれば True。"""
    return any(any(k in lab_text for k in tag_dict.get(s, [])) for s in selected)


def rank_labs(labs, F):
    """相談文・タグと研究室データの照合(決まったルール)。おすすめ度(5段階の星)付きの候補一覧を返す。"""
    out = []
    for _, row in labs.iterrows():
        if not str(row.get("research_fields") or "").strip():
            continue
        lab_text = " ".join(str(row[c] or "") for c in ("lab_name", "research_fields", "achievements", "equipment"))
        field_kws = [k.strip() for k in str(row["research_fields"]).replace("、", ",").split(",") if k.strip()]
        hit = [k for k in field_kws if k in (F["txt"] or "")]
        w = sum(2 if field_kws.index(k) < 2 else 1 for k in hit)
        part = dict(text=min(TAG_POINTS["text"], round(TAG_POINTS["text"] * w / 4)))
        part["kw"] = TAG_POINTS["kw"] if _tag_any(lab_text, KW_TAGS, F["kws"]) else 0
        part["area"] = TAG_POINTS["area"] if _tag_any(lab_text, AREAS, F["areas"]) else 0
        part["goal"] = TAG_POINTS["goal"] if _tag_any(lab_text, GOALS, F["goals"]) else 0
        part["data"] = TAG_POINTS["data"] if _tag_any(lab_text, DATA, F["data"]) else 0
        total = sum(part.values())
        if total <= 0:
            continue
        stars = 5 if total >= 75 else 4 if total >= 55 else 3 if total >= 35 else 2 if total >= 15 else 1
        out.append(dict(lab=row, total=total, stars=stars, part=part, hit=hit))
    out.sort(key=lambda x: -x["total"])
    return out


def analyze_request(F):
    """相談文とタグを LLM(ai_summarize / ai_classify)で整理する。AI が使えないときは簡易ルールで代替する。"""
    tags_txt = " / ".join(F["areas"] + F["goals"] + F["data"])
    full = f"{F['txt'] or ''} {tags_txt}".strip() or "(相談文の記入なし)"
    summary = ""
    try:
        sum_input = ("以下の相談内容を必ず日本語で80字以内に要約してください。"
                     f"相談内容: {F['txt'] or '(自由記述なし)'} タグ: {tags_txt or '(なし)'}")
        res = run_query(f"SELECT ai_summarize({escape(sum_input[:2000])}, 80) AS s", quiet=True)
        if not res.empty:
            summary = str(res.iloc[0]["s"] or "")
    except Exception:
        summary = ""
    if not summary:
        ss = [s.strip() for s in re.split(r"(?<=[。!\n])", F["txt"] or "") if s.strip()]
        summary = "".join(ss[:2]) or "相談文とタグを入力すると、AI が内容を整理します。"
    typ = ""
    try:
        cls_text = ("判定基準: 原因が分からずデータを取って分析する必要がある相談は研究型。"
                    "既存ツールの導入や記録の電子化・集計の自動化だけで済む相談は改善型。相談文: " + full[:1500])
        res2 = run_query(f"SELECT ai_classify({escape(cls_text)}, array('研究型', '改善型')) AS t", quiet=True)
        if not res2.empty:
            typ = str(res2.iloc[0]["t"] or "")
    except Exception:
        typ = ""
    if "研究" not in typ and "改善" not in typ:
        kaizen = len(re.findall(r"Excel|エクセル|紙|一覧|集計|入力|手で|転記", F["txt"] or ""))
        kenkyu = len(re.findall(r"原因|前ぶれ|予兆|ばらつ|予測|最適|安定|判定|推定|見つけ|故障|品質|技術を引き継", F["txt"] or ""))
        typ = "研究型" if kenkyu >= kaizen else "改善型"
    typ = "研究型" if "研究" in typ else "改善型"
    reason = ("原因の特定や予測など、答えが分かっていない問いを含むため、卒論・修論の研究テーマにできます。"
              if typ == "研究型"
              else "やり方は既に分かっていて、道具の導入で解決できるため、有償の技術インターンとして提案します。")
    return dict(summary=summary, type=typ, type_reason=reason)


def theme_and_stages(r, typ, hits):
    """研究室の専門と相談の接点から、研究テーマ案と12か月3段階の進み方を作る。"""
    field = str(r["research_fields"] or "").split(",")[0].strip() or "相談"
    k = hits[0] if hits else field
    if typ == "改善型":
        title = f"{k}の記録・集計の仕組みづくり(技術インターン)"
        stages = [
            ("現状の把握", "今の記録の流れと手間を洗い出す", "業務フロー図"),
            ("仕組みの試作", "既存ツールで一覧・集計の仕組みを作る", "試作ツール"),
            ("定着", "社員が自分で使えるようにして引き継ぐ", "操作マニュアル"),
        ]
    else:
        title = f"{k}に関わる課題の要因分析と改善手法の研究({field})"
        stages = [
            ("現状の把握", f"{k}に関わるデータを測定し、現状のばらつきを数値で示す", "計測計画書・データセット"),
            ("原因の絞り込み", f"{field}の手法で要因を分析し、主な原因を2〜3に絞る", "分析レポート(中間評価)"),
            ("改善策の試行", "改善策を試作して現場で効果を確かめ、社員に引き継ぐ", "試作ツール・操作マニュアル"),
        ]
    return title, stages


def draft_application(comp, F, cand, lab):
    """相談内容と研究室情報から、LLM が共同研究の申請文の下書きを作る。失敗時は定型文で代替する。"""
    comp_name = str(comp["company_name"]) if comp is not None and pd.notna(comp["company_name"]) else "弊社"
    ind = (F or {}).get("ind") or (str(comp["industry"]) if comp is not None and pd.notna(comp["industry"]) else "製造業")
    pref = (F or {}).get("pref") or (str(comp["prefecture"]) if comp is not None and pd.notna(comp["prefecture"]) else "")
    lab_name = str(lab["lab_name"])
    field0 = str(lab["research_fields"] or "").split(",")[0].strip() or "ご研究"
    typ = cand["type"] if cand else "研究型"
    issue = (cand["summary"] if cand else None) or (F or {}).get("txt") or "業務上の課題"
    prompt = ("次の情報から、大学研究室への共同研究の申請文を日本語で250字以内で作ってください。"
              "構成: 挨拶、自社の課題、相手研究室への関心(研究分野に触れる)、共同研究のお願い、結び。"
              "宛名・署名・日付は入れないでください。改行は1回までにしてください。\n"
              f"申請企業: {comp_name}({ind}、{pref})\n"
              f"相談内容: {issue}\n"
              f"相談の判定: {typ}\n"
              f"相手研究室: {lab_name}({lab['university'] or ''} {lab['research_fields'] or ''})")
    try:
        res = run_query(f"SELECT ai_query('databricks-meta-llama-3-3-70b-instruct', {escape(prompt[:3000])}, 700) AS a", quiet=True)
        if not res.empty:
            draft = str(res.iloc[0]["a"] or "").strip()
            if draft:
                return draft
    except Exception:
        pass
    return (f"はじめまして。{comp_name}では{ind}を中心に事業を展開しております。現在、{issue}という課題に取り組んでおります。"
            f"{lab_name}の{field0}に関する研究に大変興味があり、共同研究をご検討いただければ幸いです。"
            "まずはオンラインでご相談させていただければと思います。何卒よろしくお願いいたします。")


TYPE_LABELS = {
    "COMPANY_ADMIN": "中小企業用アカウント",
    "COMPANY_EMPLOYEE": "中小企業従業員アカウント",
    "LAB": "大学・研究室アカウント",
    "STUDENT": "学生アカウント",
}

# --- 検索フィルター用の定義 ---
PREFS = ["北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県", "茨城県", "栃木県", "群馬県", "埼玉県", "千葉県", "東京都", "神奈川県", "新潟県", "富山県", "石川県", "福井県", "山梨県", "長野県", "岐阜県", "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府", "兵庫県", "奈良県", "和歌山県", "鳥取県", "島根県", "岡山県", "広島県", "山口県", "徳島県", "香川県", "愛媛県", "高知県", "福岡県", "佐賀県", "長崎県", "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県"]
LAB_FIELD_TREE = {
    "情報・AI": {
        "AI・機械学習": ["機械学習", "深層学習", "推薦", "AI"],
        "画像・認識": ["画像"],
        "言語・テキスト": ["自然言語", "言語モデル", "チャットボット", "テキスト"],
        "IoT・センサ": ["IoT", "センサ", "エッジ", "ドローン"],
        "ロボット・自動化": ["ロボット", "制御", "自動化"],
    },
    "データ・数理": {
        "統計・需要予測": ["統計", "需要予測", "データ"],
        "最適化・経営": ["数理", "最適化"],
    },
    "生命・医療": {
        "医療・生体情報": ["生体", "医療", "医用"],
        "農業・食品": ["農業", "収穫", "気象", "生育"],
    },
    "社会基盤・材料": {
        "土木・構造": ["構造", "劣化", "インフラ", "土木"],
        "材料・化学": ["材料", "ケモインフォ"],
    },
}
COMPANY_FIELD_TREE = {
    "製造・ものづくり": ["製造業", "繊維", "金属加工", "樹脂成形", "電子部品", "めっき・表面処理", "食品製造", "その他製造業"],
    "IT・ソフトウェア": ["ソフトウェア"],
    "エネルギー・建設": ["エネルギー", "建設"],
    "物流・倉庫": ["物流", "倉庫業"],
    "医療": ["医療機器"],
    "食品・農業": ["食品", "農業"],
}

# --- 共同研究候補サーチ用のタグ定義(参照: L2L_別バージョン_参考)---
INDS = ["金属加工", "樹脂成形", "電子部品", "めっき・表面処理", "食品製造", "その他製造業"]
STARTS = ["来年4月(研究室の配属時期)", "来年10月", "時期は相談したい"]
AREAS = {
    "品質のばらつき・不良": ["品質", "不良", "ばらつき", "疲労", "強度", "溶接", "材料"],
    "設備の故障・停止": ["故障", "予兆", "異常検知", "時系列", "状態監視", "機械学習", "センサ"],
    "検査・見落とし": ["画像", "検査", "外観", "深層学習", "認識", "カメラ"],
    "熟練技能の引き継ぎ": ["熟練", "技能", "伝承", "動作分析", "人間工学", "引き継"],
    "表面処理・材料": ["材料", "表面", "めっき", "塗装", "腐食", "化学"],
    "熱・温度": ["熱", "温度", "流体", "冷却", "空調", "省エネ"],
    "作業の負担・安全": ["ロボット", "制御", "自動化", "人間工学", "作業"],
    "電気代・省エネ": ["電力", "省エネ", "エネルギー", "電流", "インバータ"],
    "記録・集計の手間": ["データ", "統計", "最適化", "生産計画"],
    "生産計画・段取り": ["生産計画", "工程", "最適化", "在庫", "スケジュール"],
}
GOALS = {
    "原因を突き止めたい": ["材料", "強度", "疲労", "解析", "計測", "センサ", "統計", "熱", "化学", "腐食", "劣化"],
    "故障の前ぶれを見つけたい": ["異常検知", "予兆", "時系列", "機械学習", "振動", "音", "センサ", "電流"],
    "自動で判定・自動化したい": ["画像", "深層学習", "認識", "ロボット", "制御", "自動化", "機械学習"],
    "技能を若手に引き継ぎたい": ["熟練", "技能", "伝承", "動作分析", "人間工学", "引き継"],
    "コスト・電気代を下げたい": ["電力", "省エネ", "エネルギー", "最適化", "インバータ", "熱"],
    "記録・集計を楽にしたい": ["データ", "統計", "最適化", "生産計画", "スケジュール"],
}
DATA = {
    "電流・電力のログ": ["電力", "電流", "センサ", "計測", "IoT", "機械学習", "時系列"],
    "写真・画像": ["画像", "深層学習", "認識", "カメラ"],
    "温度・条件の記録": ["熱", "温度", "計測", "センサ", "統計", "化学", "材料"],
    "音・振動": ["音", "振動", "音響", "センサ", "時系列", "機械学習"],
    "紙の記録だけ": ["データ", "統計", "生産計画", "最適化"],
    "まだない(これから測る)": ["計測", "センサ", "IoT", "データ"],
}
KW_TAGS = {
    "画像認識・検査": ["画像", "認識", "検査", "深層学習", "カメラ"],
    "機械学習・AI": ["機械学習", "深層学習", "AI", "データ"],
    "ロボット・自動化": ["ロボット", "制御", "自動化"],
    "材料・強度": ["材料", "強度", "疲労", "金属", "破壊"],
    "センサ・計測": ["センサ", "計測", "IoT", "振動", "温度"],
    "熱・流体": ["熱", "流体", "温度", "冷却", "省エネ"],
    "生産計画・最適化": ["最適化", "生産計画", "統計", "需要予測", "スケジュール"],
    "音・振動": ["音", "振動", "音響"],
    "電力・省エネ": ["電力", "省エネ", "エネルギー", "電流"],
    "人間工学・技能": ["人間工学", "技能", "熟練", "動作"],
}
TAG_POINTS = dict(text=40, kw=20, area=20, goal=10, data=10)
STAGE_MONTHS = ["1〜4か月目", "5〜8か月目", "9〜12か月目"]

def lab_pref(addr):
    return next((p for p in PREFS if p in str(addr or "")), None)
# ============ ログイン・アカウント登録 ============
ACCOUNT_COLS = "account_id, email, password_salt, password_hash, account_type, display_name, company_id, lab_id, student_id"
if "auth" not in st.session_state:
    st.session_state["auth"] = None

accounts = run_query(f"SELECT {ACCOUNT_COLS} FROM workspace.matching.accounts")

if st.session_state["auth"] is None:
    st.title("ログイン・アカウント登録")
    tab_login, tab_reg = st.tabs(["ログイン", "アカウント登録"])
    with tab_login:
        with st.form("login", border=True):
            le = st.text_input("メールアドレス")
            lp = st.text_input("パスワード", type="password")
            if st.form_submit_button("ログイン", type="primary"):
                fresh = run_query(f"SELECT {ACCOUNT_COLS} FROM workspace.matching.accounts")
                row = fresh[fresh["email"] == le.strip().lower()]
                if row.empty or hash_password(lp, row.iloc[0]["password_salt"]) != row.iloc[0]["password_hash"]:
                    st.error("メールアドレスまたはパスワードが違います。")
                else:
                    st.session_state["auth"] = row.iloc[0].to_dict()
                    st.rerun()
    with tab_reg:
        atype_label = st.radio("アカウント種別を選択", list(TYPE_LABELS.values()), horizontal=True)
        type_key = {v: k for k, v in TYPE_LABELS.items()}[atype_label]
        with st.form("register", border=True):
            dname = st.text_input("氏名・担当者名 *")
            email = st.text_input("メールアドレス *")
            pw = st.text_input("パスワード *", type="password")
            st.divider()
            choice = None
            cn = ci = cp = cd = ce = cfy = cemp = ccap = caddr = chp = cpast = None
            ln = lu = lprof = lf = le2 = lc = laddr = lhp = lach = leq = None
            company_id = lab_id = student_id = None
            if type_key in ("COMPANY_ADMIN", "COMPANY_EMPLOYEE"):
                companies_r = run_query("SELECT company_id, company_name FROM workspace.matching.companies ORDER BY company_id")
                choice = st.selectbox("所属企業", ["新規登録"] + (companies_r["company_name"].tolist() if not companies_r.empty else []))
                if choice == "新規登録":
                    cn = st.text_input("会社名 *")
                    ci = st.text_input("業種")
                    cp = st.text_input("都道府県")
                    cd = st.text_area("技術課題・研究テーマ候補(LLMマッチングに使用) *")
                    ce = st.text_input("代表メールアドレス")
                    cfy = st.number_input("設立年", 1800, 2030, value=None, step=1)
                    cemp = st.number_input("従業員数", 1, 10000, value=None, step=1)
                    ccap = st.text_input("資本金(例: 3,000万円)")
                    caddr = st.text_input("住所")
                    chp = st.text_input("ホームページURL")
                    cpast = st.text_area("過去の共同研究・実績")
            elif type_key == "LAB":
                labs_r = run_query("SELECT lab_id, lab_name FROM workspace.matching.labs ORDER BY lab_id")
                choice = st.selectbox("所属研究室", ["新規登録"] + (labs_r["lab_name"].tolist() if not labs_r.empty else []))
                if choice == "新規登録":
                    lu = st.text_input("大学")
                    ln = st.text_input("研究室名 *")
                    lprof = st.text_input("教員名")
                    lf = st.text_area("研究分野(LLMマッチングに使用) *")
                    lc = st.number_input("受け入れ定員", 0, 50)
                    le2 = st.text_input("代表メールアドレス")
                    laddr = st.text_input("研究室住所")
                    lhp = st.text_input("研究室ホームページURL")
                    lach = st.text_area("研究実績・代表論文")
                    leq = st.text_area("研究設備")
            else:
                sn = st.text_input("氏名(プロフィール) *")
                su = st.text_input("大学")
                sd = st.text_input("学部・学科")
                sg = st.number_input("学年", 1, 6)
                ss = st.text_area("スキル")
                si = st.text_area("興味分野 *")
            if st.form_submit_button("アカウントを作成", type="primary"):
                if not dname or not email or not pw:
                    st.error("氏名・メールアドレス・パスワードは必須です。")
                elif email.strip().lower() in accounts["email"].tolist():
                    st.error("このメールアドレスは既に登録されています。")
                elif type_key in ("COMPANY_ADMIN", "COMPANY_EMPLOYEE") and choice == "新規登録" and (not cn or not cd):
                    st.error("会社名と技術課題は必須です。")
                elif type_key == "LAB" and choice == "新規登録" and (not ln or not lf):
                    st.error("研究室名と研究分野は必須です。")
                elif type_key == "STUDENT" and not si:
                    st.error("興味分野は必須です。")
                else:
                    if type_key in ("COMPANY_ADMIN", "COMPANY_EMPLOYEE"):
                        if choice == "新規登録":
                            run_query(
                                f"INSERT INTO workspace.matching.companies "
                                f"(company_name, industry, prefecture, description, email, founded_year, employee_count, capital, address, hp_url, past_research) "
                                f"VALUES ({escape(cn)}, {escape(ci)}, {escape(cp)}, {escape(cd)}, {escape(ce)}, "
                                f"{int(cfy) if cfy else 'NULL'}, {int(cemp) if cemp else 'NULL'}, {escape(ccap)}, {escape(caddr)}, {escape(chp)}, {escape(cpast)})"
                            )
                            company_id = int(run_query("SELECT company_id FROM workspace.matching.companies ORDER BY company_id DESC LIMIT 1").iloc[0, 0])
                        else:
                            company_id = int(companies_r.loc[companies_r["company_name"] == choice, "company_id"].iloc[0])
                    elif type_key == "LAB":
                        if choice == "新規登録":
                            run_query(
                                f"INSERT INTO workspace.matching.labs "
                                f"(university, lab_name, professor, research_fields, capacity, email, address, hp_url, achievements, equipment) "
                                f"VALUES ({escape(lu)}, {escape(ln)}, {escape(lprof)}, {escape(lf)}, {int(lc)}, {escape(le2)}, "
                                f"{escape(laddr)}, {escape(lhp)}, {escape(lach)}, {escape(leq)})"
                            )
                            lab_id = int(run_query("SELECT lab_id FROM workspace.matching.labs ORDER BY lab_id DESC LIMIT 1").iloc[0, 0])
                        else:
                            lab_id = int(labs_r.loc[labs_r["lab_name"] == choice, "lab_id"].iloc[0])
                    else:
                        run_query(
                            f"INSERT INTO workspace.matching.students (name, university, department, grade, skills, interests, email) "
                            f"VALUES ({escape(sn)}, {escape(su)}, {escape(sd)}, {int(sg)}, {escape(ss)}, {escape(si)}, {escape(email)})"
                        )
                        student_id = int(run_query("SELECT student_id FROM workspace.matching.students ORDER BY student_id DESC LIMIT 1").iloc[0, 0])
                    salt = secrets.token_hex(16)
                    h = hash_password(pw, salt)
                    run_query(
                        f"INSERT INTO workspace.matching.accounts (email, password_salt, password_hash, account_type, display_name, company_id, lab_id, student_id) "
                        f"VALUES ({escape(email.strip().lower())}, {escape(salt)}, {escape(h)}, {escape(type_key)}, {escape(dname)}, "
                        f"{company_id if company_id else 'NULL'}, {lab_id if lab_id else 'NULL'}, {student_id if student_id else 'NULL'})"
                    )
                    st.success("アカウントを作成しました。「ログイン」タブからログインしてください。")
    st.stop()

# ============ ログイン後共通処理 ============
auth = st.session_state["auth"]
role = auth["account_type"]

with st.sidebar:
    st.markdown(f"**{auth['display_name']}**")
    st.caption(TYPE_LABELS[role])
    if st.button("ログアウト"):
        st.session_state["auth"] = None
        for k in ("cand", "cand_F", "ranked", "cand_hit", "rec", "rec2"):
            st.session_state.pop(k, None)
        st.rerun()

# --- データ読み込み ---
students = run_query("SELECT student_id, name, university, department, grade, skills, interests, email FROM workspace.matching.students ORDER BY student_id")
labs = run_query("SELECT lab_id, university, department, lab_name, professor, research_fields, capacity, email, address, hp_url, achievements, equipment FROM workspace.matching.labs ORDER BY lab_id")
companies = run_query("SELECT company_id, company_name, industry, prefecture, description, email, founded_year, employee_count, capital, address, hp_url, past_research FROM workspace.matching.companies ORDER BY company_id")

if role == "LAB" and auth["lab_id"]:
    app_filter = f"m.lab_id = {int(auth['lab_id'])}"
elif role in ("COMPANY_ADMIN", "COMPANY_EMPLOYEE") and auth["company_id"]:
    app_filter = f"m.company_id = {int(auth['company_id'])}"
else:
    app_filter = "1 = 1"  # STUDENT は全ての共同研究のチャットを閲覧・投稿可能

applications = run_query(f"""
    SELECT m.matching_id, m.status, ROUND(m.score, 2) AS score, m.created_at,
           l.lab_id, l.lab_name, l.professor, l.university, l.capacity,
           l.address AS lab_address, l.hp_url AS lab_hp_url, l.achievements, l.equipment,
           c.company_id, c.company_name, c.industry, c.prefecture, c.employee_count,
           c.founded_year, c.capital, c.address AS company_address, c.hp_url AS company_hp_url,
           c.description, c.past_research
    FROM workspace.matching.matchings m
    LEFT JOIN workspace.matching.labs l ON m.lab_id = l.lab_id
    LEFT JOIN workspace.matching.companies c ON m.company_id = c.company_id
    WHERE m.match_type = 'LAB' AND {app_filter}
    ORDER BY m.matching_id DESC
""")

# --- ページナビゲーション(役割別)---
PAGES_BY_ROLE = {
    "COMPANY_ADMIN": ["研究室紹介・検索ページ", "申請状況", "共同研究専用チャット", "設定"],
    "COMPANY_EMPLOYEE": ["研究室紹介・検索ページ", "申請状況", "共同研究専用チャット"],
    "LAB": ["共同研究確認ページ(承認)", "共同研究専用チャット", "研究室紹介・検索ページ"],
    "STUDENT": ["研究室紹介・検索ページ", "共同研究専用チャット"],
}
PAGES = PAGES_BY_ROLE[role]
HIDDEN_PAGES = ["研究室詳細ページ", "共同研究申請ページ"]  # サイドバー非掲載(ボタン遷移のみ)
VALID_PAGES = PAGES + HIDDEN_PAGES
nav_target = st.session_state.pop("nav_target", None)
if nav_target in VALID_PAGES:
    st.session_state["_page_sel"] = nav_target
if st.session_state.get("_page_sel") not in VALID_PAGES:
    st.session_state["_page_sel"] = PAGES[0]
# Databricks 風ナビ(テキストのみのボタンメニュー)
def _nav_click(p):
    st.session_state["_page_sel"] = p

st.sidebar.markdown('<span class="nav-header">ページ</span>', unsafe_allow_html=True)
for p in PAGES:
    st.sidebar.button(
        p,
        key=f"nav_{p}",
        type="primary" if p == st.session_state["_page_sel"] else "secondary",
        use_container_width=True,
        on_click=_nav_click,
        args=(p,),
    )
page = st.session_state["_page_sel"]  # 非掲載ページ(研究室詳細・共同研究申請)も選択状態として保持される
st.title(page)


# ============ 研究室紹介・検索ページ ============
if page == "研究室紹介・検索ページ":
    if role in ("COMPANY_ADMIN", "COMPANY_EMPLOYEE"):
        my_comp = companies[companies["company_id"] == auth["company_id"]]
        my = my_comp.iloc[0] if not my_comp.empty else None
        st.subheader("共同研究の候補を探す")
        st.caption("困っていることをタグで選ぶと、AI が相談内容を整理します。確認してから研究室を検索します。")
        c1, c2, c3 = st.columns(3)
        with c1:
            q_ind = st.selectbox("業種", INDS, index=(INDS.index(my["industry"]) if my is not None and my["industry"] in INDS else len(INDS) - 1), key="q_ind")
        with c2:
            q_pref = st.selectbox("所在地", PREFS, index=(PREFS.index(my["prefecture"]) if my is not None and my["prefecture"] in PREFS else 12), key="q_pref")
        with c3:
            q_start = st.selectbox("開始の希望時期", STARTS, key="q_start")
        q_txt = st.text_area("困っていること(自由に書く)", key="q_txt", height=110, placeholder="例: 溶接の仕上がりが作業者によってばらつき、不良が月に数件出ています。")
        m1, m2 = st.columns(2)
        with m1:
            q_areas = st.multiselect("困りごとの種類(3つまで)", list(AREAS.keys()), max_selections=3, key="q_areas")
            q_goals = st.multiselect("研究で得たいこと(3つまで)", list(GOALS.keys()), max_selections=3, key="q_goals")
        with m2:
            q_data = st.multiselect("今あるデータ(3つまで)", list(DATA.keys()), max_selections=3, key="q_data")
            q_kws = st.multiselect("研究内容・分野のキーワード", list(KW_TAGS.keys()), key="q_kws")
        if st.button("① 内容を整理して確認", type="primary", key="q_analyze"):
            F = dict(txt=q_txt, areas=q_areas, goals=q_goals, data=q_data, kws=q_kws, ind=q_ind, pref=q_pref, start=q_start)
            st.session_state["cand_F"] = F
            st.session_state["cand"] = analyze_request(F)
            st.session_state.pop("ranked", None)
        cand = st.session_state.get("cand")
        if cand:
            with st.container(border=True):
                st.markdown("#### 相談内容の整理(AI による要約)")
                st.write(f"**要約:** {cand['summary']}")
                box = st.success if cand["type"] == "研究型" else st.warning
                box(f"**{cand['type']}** {cand['type_reason']}")
                st.caption("内容を直すときは、上のフォームを変えて「① 内容を整理して確認」を押してください。")
                if st.button("② この内容で研究室を検索", type="primary", key="q_search"):
                    st.session_state["ranked"] = rank_labs(labs, st.session_state["cand_F"])
        ranked = st.session_state.get("ranked")
        if ranked:
            st.subheader("研究室候補(おすすめ度は5段階の星)")
            for r in ranked[:8]:
                lab_r = r["lab"]
                star_disp = "★" * r["stars"] + "☆" * (5 - r["stars"])
                with st.container(border=True):
                    col1, col2 = st.columns([4, 1])
                    with col1:
                        st.markdown(f"**{lab_r['lab_name']}** — {lab_r['university'] or ''}")
                        st.caption(f"研究分野: {lab_r['research_fields'] or '—'} / 教員名: {lab_r['professor'] or '—'}")
                        st.caption(f"相談との接点: {'、'.join(r['hit']) if r['hit'] else '—(タグからの一致)'}")
                    with col2:
                        st.markdown(f"#### {star_disp}")
                        if st.button("詳細を見る", key=f"cand_{int(lab_r['lab_id'])}"):
                            st.session_state["sel_lab_id"] = int(lab_r["lab_id"])
                            st.session_state["cand_hit"] = r["hit"]
                            goto("研究室詳細ページ")

        st.divider()

    st.subheader("検索・一覧表示")
    if role in ("COMPANY_ADMIN", "COMPANY_EMPLOYEE"):
        target = "研究室"
    else:
        target = st.radio("検索対象", ["研究室", "中小企業"], horizontal=True, key="search_target")

    fcol1, fcol2, fcol3, fcol4 = st.columns(4)
    if target == "研究室":
        present = {p for p in (lab_pref(x) for x in labs["address"]) if p} if not labs.empty else set()
        prefs = [p for p in PREFS if p in present]  # 北から順
        with fcol1:
            pref_f = st.selectbox("地域", ["すべて"] + prefs, key="f_pref")
        with fcol2:
            major_f = st.selectbox("大分野", ["すべて"] + list(LAB_FIELD_TREE.keys()), key="f_major")
        subs = list(LAB_FIELD_TREE[major_f].keys()) if major_f != "すべて" else []
        with fcol3:
            sub_f = st.selectbox("小分野", ["すべて"] + subs, key="f_sub")
        with fcol4:
            kw = st.text_input("キーワード検索(研究室名・大学・研究分野)", key="kw_search")
        if labs.empty:
            shown = labs
        else:
            mask = pd.Series(True, index=labs.index)
            if pref_f != "すべて":
                mask &= labs["address"].apply(lambda a: lab_pref(a) == pref_f)
            if sub_f != "すべて":
                kws = LAB_FIELD_TREE[major_f][sub_f]
                mask &= labs["research_fields"].apply(lambda t: any(w in str(t) for w in kws))
            elif major_f != "すべて":
                kws = [w for s in LAB_FIELD_TREE[major_f].values() for w in s]
                mask &= labs["research_fields"].apply(lambda t: any(w in str(t) for w in kws))
            if kw:
                k = kw.lower()
                mask &= labs.apply(
                    lambda r: any(k in str(r[c]).lower() for c in ("lab_name", "university", "department", "research_fields", "address")),
                    axis=1,
                )
            shown = labs[mask]
        if shown.empty:
            st.info("該当する研究室がありません。")
        else:
            for _, r in shown.iterrows():
                with st.container(border=True):
                    col1, col2 = st.columns([4, 1])
                    with col1:
                        st.markdown(f"**{r['lab_name']}** — {r['university'] or ''} {r['department'] or ''}")
                        st.caption(f"研究分野: {r['research_fields'] or '—'} / 定員: {r['capacity'] if r['capacity'] is not None else '—'}")
                    with col2:
                        if st.button("詳細を見る", key=f"list_{int(r['lab_id'])}"):
                            st.session_state["sel_lab_id"] = int(r["lab_id"])
                            goto("研究室詳細ページ")
    else:
        present_c = {p for p in companies["prefecture"].tolist() if p} if not companies.empty else set()
        c_prefs = [p for p in PREFS if p in present_c]  # 北から順
        c_inds = sorted({i for i in companies["industry"].tolist() if i}) if not companies.empty else []
        ctree = {m: [i for i in subs if i in c_inds] for m, subs in COMPANY_FIELD_TREE.items()}
        ctree = {m: v for m, v in ctree.items() if v}
        unmapped = [i for i in c_inds if not any(i in v for v in COMPANY_FIELD_TREE.values())]
        if unmapped:
            ctree["その他"] = unmapped
        with fcol1:
            pref_f = st.selectbox("地域", ["すべて"] + c_prefs, key="f_pref")
        with fcol2:
            major_f = st.selectbox("大分野", ["すべて"] + list(ctree.keys()), key="f_major")
        csubs = ctree.get(major_f, []) if major_f != "すべて" else []
        with fcol3:
            sub_f = st.selectbox("小分野(業種)", ["すべて"] + csubs, key="f_sub")
        with fcol4:
            kw = st.text_input("キーワード検索(会社名・技術課題)", key="kw_search")
        if companies.empty:
            shown_c = companies
        else:
            mask = pd.Series(True, index=companies.index)
            if pref_f != "すべて":
                mask &= companies["prefecture"] == pref_f
            if sub_f != "すべて":
                mask &= companies["industry"] == sub_f
            elif major_f != "すべて":
                mask &= companies["industry"].isin(ctree[major_f])
            if kw:
                k = kw.lower()
                mask &= companies.apply(
                    lambda r: any(k in str(r[c]).lower() for c in ("company_name", "industry", "prefecture", "description")),
                    axis=1,
                )
            shown_c = companies[mask]
        if shown_c.empty:
            st.info("該当する中小企業がありません。")
        else:
            for _, r in shown_c.iterrows():
                with st.container(border=True):
                    st.markdown(f"**{r['company_name']}** — {r['industry'] or '—'} / {r['prefecture'] or '—'}")
                    st.caption(f"従業員数: {int(r['employee_count']) if r['employee_count'] is not None and not pd.isna(r['employee_count']) else '—'}名 / 設立: {int(r['founded_year']) if r['founded_year'] is not None and not pd.isna(r['founded_year']) else '—'}年")
                    with st.expander("企業の詳細情報"):
                        st.write(f"**資本金:** {r['capital'] or '—'}")
                        st.write(f"**住所:** {r['address'] or '—'}")
                        if r["hp_url"]:
                            st.markdown(f"**ホームページ:** [{r['hp_url']}]({r['hp_url']})")
                        st.write(f"**技術課題・研究テーマ候補:** {r['description'] or '—'}")
                        st.write(f"**過去の共同研究・実績:** {r['past_research'] or '—'}")

# ============ 研究室詳細ページ ============
elif page == "研究室詳細ページ":
    if st.button("一覧に戻る"):
        goto("研究室紹介・検索ページ")
    if "sel_lab_id" not in st.session_state:
        st.info("「研究室紹介・検索ページ」から研究室を選択してください。")
    else:
        lab = labs[labs["lab_id"] == st.session_state["sel_lab_id"]]
        if lab.empty:
            st.warning("研究室が見つかりません。")
        else:
            r = lab.iloc[0]
            st.markdown(f"### {r['lab_name']}")
            st.write(f"**大学:** {r['university'] or '—'} / **系・学科:** {r['department'] or '—'}")
            st.write(f"**教員名:** {r['professor'] or '—'} / **受け入れ定員:** {r['capacity'] if r['capacity'] is not None else '—'}")
            st.write(f"**研究分野:** {r['research_fields'] or '—'}")
            st.write(f"**連絡先:** {r['email'] or '—'}")
            st.write(f"**住所:** {r['address'] or '—'}")
            if r['hp_url']:
                st.markdown(f"**ホームページ:** [{r['hp_url']}]({r['hp_url']})")
            else:
                st.write("**ホームページ:** —")
            st.write(f"**研究実績・代表論文:** {r['achievements'] or '—'}")
            st.write(f"**研究設備・環境:** {r['equipment'] or '—'}")
            cand = st.session_state.get("cand")
            typ = cand["type"] if cand else "研究型"
            hits = st.session_state.get("cand_hit") or []
            title, stages = theme_and_stages(r, typ, hits)
            st.markdown("#### 研究テーマ案")
            st.write(f"**{title}**")
            st.caption("※相談内容と研究室の専門から自動生成した案です。実際のテーマは打診・チャットで調整します。")
            st.markdown("#### 共同研究の進み方のイメージ(12か月・3段階)")
            scols = st.columns(3)
            for i, (c, s) in enumerate(zip(scols, stages)):
                with c:
                    with st.container(border=True):
                        st.caption(STAGE_MONTHS[i])
                        st.markdown(f"**{i + 1}. {s[0]}**")
                        st.write(s[1])
                        st.caption(f"成果物: {s[2]}")
            if role == "COMPANY_ADMIN":
                if st.button("この研究室に共同研究を申請", type="primary"):
                    st.session_state["apply_lab_id"] = int(r["lab_id"])
                    goto("共同研究申請ページ")
                st.caption("※申請ページが開きます")

# ============ 共同研究申請ページ(中小企業用アカウントのみ)============
elif page == "共同研究申請ページ":
    if labs.empty:
        st.info("研究室が登録されていません。")
    else:
        my_comp = companies[companies["company_id"] == auth["company_id"]]
        me = my_comp.iloc[0] if not my_comp.empty else None
        comp_name = me["company_name"] if me is not None else "(未設定)"
        st.write(f"申請者: **{comp_name}**")
        default_lab = st.session_state.get("apply_lab_id")
        lab_names = labs["lab_name"].tolist()
        idx = lab_names.index(labs.loc[labs["lab_id"] == default_lab, "lab_name"].iloc[0]) if default_lab else 0
        lab_name = st.selectbox("申請先研究室", lab_names, index=idx)

        cand = st.session_state.get("cand")
        cand_F = st.session_state.get("cand_F")
        if cand and cand_F:
            with st.container(border=True):
                st.markdown("#### 相談内容(AI による整理)")
                st.write(f"**要約:** {cand['summary']}")
                (st.success if cand["type"] == "研究型" else st.warning)(f"**{cand['type']}** {cand['type_reason']}")
                st.caption("この内容を参考に、下の「AI で申請文を作成」で申請文の下書きが作成できます。")
        else:
            st.markdown("#### 相談内容の入力(申請文の参考情報)")
            st.caption("検索のおすすめ機能を使わずに来た場合は、ここで相談内容を入力すると、AI が申請文の下書きを作成できます。")
            a1, a2, a3 = st.columns(3)
            with a1:
                ap_ind = st.selectbox("業種", INDS, index=(INDS.index(me["industry"]) if me is not None and me["industry"] in INDS else len(INDS) - 1), key="a_ind")
            with a2:
                ap_pref = st.selectbox("所在地", PREFS, index=(PREFS.index(me["prefecture"]) if me is not None and me["prefecture"] in PREFS else 12), key="a_pref")
            with a3:
                ap_start = st.selectbox("開始の希望時期", STARTS, key="a_start")
            ap_txt = st.text_area("困っていること(自由に書く)", key="a_txt", height=110, placeholder="例: 溶接の仕上がりが作業者によってばらつき、不良が月に数件出ています。")
            b1, b2 = st.columns(2)
            with b1:
                ap_areas = st.multiselect("困りごとの種類(3つまで)", list(AREAS.keys()), max_selections=3, key="a_areas")
                ap_goals = st.multiselect("研究で得たいこと(3つまで)", list(GOALS.keys()), max_selections=3, key="a_goals")
            with b2:
                ap_data = st.multiselect("今あるデータ(3つまで)", list(DATA.keys()), max_selections=3, key="a_data")
                ap_kws = st.multiselect("研究内容・分野のキーワード", list(KW_TAGS.keys()), key="a_kws")

        if st.button("AI で申請文を作成", key="ai_draft"):
            F = cand_F if (cand and cand_F) else dict(txt=ap_txt, areas=ap_areas, goals=ap_goals, data=ap_data, kws=ap_kws, ind=ap_ind, pref=ap_pref, start=ap_start)
            if not (cand and cand_F):
                st.session_state["cand"] = analyze_request(F)
                st.session_state["cand_F"] = F
            lab_row = labs[labs["lab_name"] == lab_name].iloc[0]
            st.session_state["apply_body"] = draft_application(me, F, st.session_state["cand"], lab_row)

        body = st.text_area("申請内容(研究テーマ・協業したい内容) *", key="apply_body", height=200, placeholder="例: 需要予測モデルの共同研究を希望します。「AI で申請文を作成」で下書きもできます。")
        st.caption("※AI が作成した文は下書きです。内容を確認・修正してから送信してください。")
        send_clicked = st.button("申請を送信", type="primary")
        st.caption("※この申請が承認されるとチャットが送信できるようになります")
        st.caption("※契約成立にはチャットで詳細を話した後、契約成立の手続きを行います。")
        if send_clicked and body:
            tid = int(labs.loc[labs["lab_name"] == lab_name, "lab_id"].iloc[0])
            cid = int(auth["company_id"])
            run_query(
                f"INSERT INTO workspace.matching.matchings "
                f"(match_type, student_id, lab_id, company_id, status, score) "
                f"VALUES ('LAB', NULL, {tid}, {cid}, 'PENDING', NULL)"
            )
            run_query(
                f"INSERT INTO workspace.matching.messages "
                f"(matching_id, sender_type, sender_id, body, is_read) "
                f"SELECT matching_id, 'COMPANY', {cid}, {escape(body)}, false "
                f"FROM workspace.matching.matchings WHERE company_id = {cid} "
                f"ORDER BY matching_id DESC LIMIT 1"
            )
            st.session_state.pop("apply_lab_id", None)
            st.success("申請を送信しました。サイドバーの「申請状況」から確認できます。")

# ============ 確認ページ(研究室は承認操作、企業は状況確認)============
elif page in ("共同研究確認ページ(承認)", "申請状況"):
    st.subheader("共同研究申請の確認(承認通知はメッセージとして記録)")
    if applications.empty:
        st.info("申請はまだありません。")
    else:
        for _, a in applications.iterrows():
            status_label = {"PENDING": "承認待ち", "ACCEPTED": "承認済み", "REJECTED": "却下", "COMPLETED": "合意"}.get(a["status"], a["status"])
            with st.container(border=True):
                st.markdown(f"**申請ID {int(a['matching_id'])}** — {a['company_name'] or '—'} × {a['lab_name'] or '—'} — {status_label}")
                if role == "LAB":
                    with st.expander("申請企業の詳細情報"):
                        st.write(f"**業種:** {a['industry'] or '—'} / **所在:** {a['prefecture'] or '—'}")
                        st.write(f"**設立:** {int(a['founded_year']) if a['founded_year'] is not None and not pd.isna(a['founded_year']) else '—'}年 / **従業員数:** {int(a['employee_count']) if a['employee_count'] is not None and not pd.isna(a['employee_count']) else '—'}名 / **資本金:** {a['capital'] or '—'}")
                        st.write(f"**住所:** {a['company_address'] or '—'}")
                        if a['company_hp_url']:
                            st.markdown(f"**ホームページ:** [{a['company_hp_url']}]({a['company_hp_url']})")
                        else:
                            st.write("**ホームページ:** —")
                        st.write(f"**技術課題・研究テーマ候補:** {a['description'] or '—'}")
                        st.write(f"**過去の共同研究・実績:** {a['past_research'] or '—'}")
                else:
                    with st.expander("申請先研究室の詳細情報"):
                        st.write(f"**大学:** {a['university'] or '—'} / **教員名:** {a['professor'] or '—'}")
                        st.write(f"**受け入れ定員:** {int(a['capacity']) if a['capacity'] is not None and not pd.isna(a['capacity']) else '—'}名")
                        st.write(f"**住所:** {a['lab_address'] or '—'}")
                        if a['lab_hp_url']:
                            st.markdown(f"**ホームページ:** [{a['lab_hp_url']}]({a['lab_hp_url']})")
                        else:
                            st.write("**ホームページ:** —")
                        st.write(f"**研究実績・代表論文:** {a['achievements'] or '—'}")
                        st.write(f"**研究設備・環境:** {a['equipment'] or '—'}")
                if role == "LAB" and a["status"] == "PENDING":
                    col1, col2 = st.columns(2)
                    with col1:
                        if st.button("承認する", key=f"ok_{int(a['matching_id'])}"):
                            run_query(f"UPDATE workspace.matching.matchings SET status = 'ACCEPTED' WHERE matching_id = {int(a['matching_id'])}")
                            run_query(
                                f"INSERT INTO workspace.matching.messages "
                                f"(matching_id, sender_type, sender_id, body, is_read) "
                                f"VALUES ({int(a['matching_id'])}, 'LAB', {int(auth['lab_id'])}, "
                                f"{escape('共同研究の申請を承認しました。専用チャットでご連絡ください。')}, false)"
                            )
                            st.rerun()
                    with col2:
                        if st.button("却下する", key=f"no_{int(a['matching_id'])}"):
                            run_query(f"UPDATE workspace.matching.matchings SET status = 'REJECTED' WHERE matching_id = {int(a['matching_id'])}")
                            st.rerun()
                    st.caption("※この申請が承認されるとチャットが送信できるようになります")
                    st.caption("※契約成立にはチャットで詳細を話した後、契約成立の手続きを行います。")

# ============ 設定(中小企業用アカウント・管理者のみ)============
elif page == "設定":
    if role != "COMPANY_ADMIN":
        st.info("このページは中小企業用アカウント(管理者)のみ利用できます。")
    else:
        st.caption("従業員アカウント・学生アカウントからの「共同研究専用チャット」へのアクセスを制限できます。")
        cur = run_query(f"SELECT allow_employees, allow_students FROM workspace.matching.chat_settings WHERE company_id = {int(auth['company_id'])}")
        if cur.empty:
            emp_ok, stu_ok = True, True
        else:
            emp_ok = str(cur.iloc[0]["allow_employees"]).lower() == "true"
            stu_ok = str(cur.iloc[0]["allow_students"]).lower() == "true"
        emp_t = st.toggle("従業員アカウントのチャット利用を許可する", value=emp_ok)
        stu_t = st.toggle("学生アカウントのチャット利用を許可する", value=stu_ok)
        if st.button("設定を保存", type="primary"):
            run_query(f"""
                MERGE INTO workspace.matching.chat_settings t
                USING (SELECT {int(auth['company_id'])} AS company_id) s
                ON t.company_id = s.company_id
                WHEN MATCHED THEN UPDATE SET allow_employees = {str(emp_t).lower()}, allow_students = {str(stu_t).lower()}, updated_at = current_timestamp()
                WHEN NOT MATCHED THEN INSERT (company_id, allow_employees, allow_students) VALUES ({int(auth['company_id'])}, {str(emp_t).lower()}, {str(stu_t).lower()})
            """)
            st.success("設定を保存しました。")

# ============ 共同研究専用チャット ============
elif page == "共同研究専用チャット":
    active = applications[applications["status"].isin(["ACCEPTED", "COMPLETED"])] if not applications.empty else pd.DataFrame()
    if role == "STUDENT" and not active.empty:
        _settings = run_query("SELECT company_id, allow_students FROM workspace.matching.chat_settings")
        if not _settings.empty:
            blocked_c = set(_settings.loc[_settings["allow_students"].astype(str).str.lower() == "false", "company_id"].tolist())
            active = active[~active["company_id"].isin(blocked_c)]
    if role == "COMPANY_EMPLOYEE" and not chat_allowed(auth["company_id"], "employees"):
        st.warning("この企業の管理者(設定ページ)により、従業員アカウントのチャット利用が制限されています。")
    elif active.empty:
        st.info("承認済みの共同研究がありません。")
    else:
        sel_label = active.apply(lambda r: f"ID {int(r['matching_id'])}: {r['company_name']} × {r['lab_name']}", axis=1).tolist()
        sel = st.selectbox("共同研究を選択", sel_label)
        m = active.iloc[sel_label.index(sel)]
        mid = int(m["matching_id"])

        if role == "LAB":
            sender_type, sender_id, sender_label = "LAB", int(auth["lab_id"]), "研究室"
        elif role == "STUDENT":
            sender_type, sender_id, sender_label = "STUDENT", int(auth["student_id"]), "学生"
        else:
            sender_type, sender_id, sender_label = "COMPANY", int(auth["company_id"]), "企業"
        st.caption(f"{sender_label} として送信します")

        msgs = run_query(f"SELECT sender_type, body, sent_at FROM workspace.matching.messages WHERE matching_id = {mid} ORDER BY sent_at, message_id")
        chat_box = st.container(height=350)
        with chat_box:
            if msgs.empty:
                st.caption("(まだメッセージがありません)")
            for _, msg in msgs.iterrows():
                who = "企業" if msg["sender_type"] == "COMPANY" else ("研究室" if msg["sender_type"] == "LAB" else "学生")
                st.markdown(f"**{who}** ({msg['sent_at']})")
                st.write(msg["body"])
                st.divider()

        prompt = st.chat_input("メッセージを入力")
        if prompt:
            run_query(
                f"INSERT INTO workspace.matching.messages "
                f"(matching_id, sender_type, sender_id, body, is_read) "
                f"VALUES ({mid}, '{sender_type}', {sender_id}, {escape(prompt)}, false)"
            )
            st.rerun()

        if role in ("COMPANY_ADMIN", "COMPANY_EMPLOYEE") and m["status"] == "ACCEPTED" and st.button("合意して契約・書類作成へ", type="primary"):
            run_query(f"UPDATE workspace.matching.matchings SET status = 'COMPLETED' WHERE matching_id = {mid}")
            st.success("合意しました。「契約・書類作成」フェーズへ(次フェーズで実装予定)")

st.sidebar.caption("スキーマ: workspace.matching")
