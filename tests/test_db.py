"""
What the rest of Sovereign relies on in backend/db.py, written against the first version and kept for its successor.
"""

import base64
import os
import sqlite3
import subprocess
import sys
import threading
import zlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend import store as database
from backend.db import DEFAULT_DB_PATH, MIGRATIONS, PROJECT_ROOT, DatabaseManager, db
from backend.jobs import JobQueue
from backend.sharing import Sharing
from backend.tools.registry import Registry

FUTURE = "2999-01-01T00:00:00+00:00"
OLD_TIME = "2020-01-01T00:00:00"

# A whole database file written by the first version of db.py, jobs.py and sharing.py (zlib, base 85).
OLD_FILE = zlib.decompress(base64.b85decode(
    'c-rlqPjK7Vea8V&B1Ks;?Nu05<FSoo$0IS8Y><>CQ60~QYtxRpqNJ6nX1$pm%p>_EVFdy-9;iRlv>7S(CY!ysryO$bp{Jc3I_)ioB<->PE<I)@'
    ')5&G0hi0caqz`{65)?pjoy~UT`F;ij@bG@Whxh0A-ou~wh$nBaYBrU(O{+m{IWJrhL{a#rEDM70HU66tI$Y(y;V!o*oX^*UJNqAwIKrvlIqt8d'
    'es}rTW4|9?PyQfzFY)onZ)4vb`9-W8yAit~0PrPaE)|!G*F-@x>hzF3(|J`<Ny|1}x2hTY`~XvP{?3)T%Y%q#{hieFl}icf+BNZqnoX)YZO}%Q'
    'TFl>!KiDi4D<!#7d~>xV`v>KjF*$@5qn1G$wC%2x-l@nNn=9qw=2Q8t($m>cEz8ttx7*cPTj#&6)zxqnFXpON?@|eutP@Q?QgyAN*{*wKtx|ei'
    '+6)&ax^5n*+nP>UxA19X<cFn4#jVwfob9JyGwXhOKC6CRV@?6IQx&bRgzMK#gHgk#b+zHfAv#++lEm(xfi;Vgj$BXaoYBb4jrTJ>-+a`pzccau'
    '!dODObxZu<o@;srwGT{dPu0yG*1dlzV1(U1A(qIkqMdPFwkH?2D(fq2JfL!EEhMeB)}YKLjiy{#DVLs9isg;7Le6Qc)Tr&MM6-5Cvq|gG7S$2v'
    ';o2=0k;xq~dT2ZKM^~9y+oLu&q?TbvhtH0fO&f#6#Fy+F4PT~j90E$2lkX)H(#@OVi?UmG#Im(*QnT6V&RC$-P7i->MaC#&nrS%AKzN#*nyk7F'
    'QXl^&v3L9V+eghP{jR#v$7mj{Z<babuem9j>BKn`THQ8Fk4l@RwFjjq?c}jYoy^8)T)KT*eCp=EU)dOa*5cOG>r4j9qQ`T_$)j2B%AB+k3F-QE'
    '@x^_=D`1T5P}bg#_H+i`(J!t*-L4{{EKJ^<aZ?TVb=pH+<^5As$OBdXKVC_mlt&WM^tAZgD@)#D@>avw3OM4yI@RqJQVh1aM-6qCu-yUr;?v&y'
    'oDP^CHZ_Z1KXhAtAMvnC65fH#%5}Q0)x0WuCLFiiWSuaZr<kXT*k?uB;b#i*xKy5w>V^W@re*`q#PfG!2}zQ~4=3HCaB_vYtKmS_yN5!uJeZ4p'
    'GrUjBL>v6NCBm;s7~`Ery;H6s=DbVWQD|Q?OxKCEH+@#LPPa)*x7|wyy+_5#vOX%j!)Q{AcPbX;=3eZ&KDnbrYZ<METC)#N8;G{jQnrwb*7EzO'
    're!voc26|>L{TS3T{CugE5Fm5AGKX#Pe(UG7IoSaXRl6<*qPYomBCCsSkE)Vap}GkWtXl^sabb3a-0+0rubyhYu<hPY;T8x4SIAN(9@{)H_5?z'
    'G$(@X@Pg^PI~125T#rg$r^>bWV*V|Ca)PgiQhz6;{++J?0000000000@c+;B(C}1o(s_O|SIsH8g}H2QE?1~1`DJBkS;^nY=N1cv#VR#sL@t<i'
    '1xdJIwy?NJ41<ih_y4~UQvbtO00000000000J!Lk#im5>*}+gUHkI_A4tVeXsgU|xz5)OM00000006+t^XAaR<mALuIz2ixkrs<pYP?AeXBNp^'
    ')tMaP4Ahqe=YIS~=*xOV$>(xg;zT+<HzoODIPdO@{O4@HNe@Y*sna_(v*CtHbZuwX?gaa8Sg^UJ`Mk2^z5oA2NPWsz00000000000C*)x#3scm'
    'HHH$gbkcct;Jp7AQ>wrh00000000000K6Q>H^kB7iS!#qsYw1%_}zN0P$<kPS-w;hW!YVByX(+#0}F+Pg?k&jra_~<$K3n>e-QWr0000000000'
    'fG-~phmR+cf9OL6=ly>y^;k&#eQKX?000000000001(YwEFny#uL?!)5B8i7^?geVed~U2K9^f44sr3DH?Mo*gfONtn;3RMQDoY(O!n-68u{g='
    '@PGNAUszbWR}!5w7X334=Zuf7pZ(*{enMyE1Aa)>nDaGC*`kL1Mrbhkdy10t?*IQqNd0%}S9}8i000000001hi$N+DyOlJkePCL9s&4ME@uAqw'
    'B(ZF5o78MJF2=5l4aykVp)BUj|NmIv3jhEB00000006!`yyd+4pDL#PH~-e1x>-AXuzdI6F5`FgnrWz>$6e3oz_jY&^Z)a?dBwZ`|5t%800000'
    '000000JuPWLre<A<kiv9v>1Bhzqq)txUl}#`bKHZeg8j{`fDNePkaRc000000001hFO2!2OOuiyCX=IrP_9yAr$w1Pa(XMjRLNzR^WLqzvapn2'
    '@;(7DFJ4MZg5YU69}6%K3~GgG<qCPecv@rb{r@LI>QlY~0000000000z$-x_HYrxAF_eg<lg>i|=l#EM1^EI1000000002I%8cRu9{>OV00000'
    '0Kok}000000000004_WesZWJu;$tE8TI%QHKf3(uvEPrcCx4K<m-u+(x3TYz{6Z+i%CQ?<sFxSjiG+0Rn)uN*n^bkG8T*<|nZLRGV6#-Ll;leB'
    '&DE0ZACzat<PbbxRjWIWO6i@7ys^1bE^a=R-zq(w4OOX`b*k<XwtK3ww$6WBtE=+X+REEorG9FfVV_Y8m)A*^>TSmW@->SRo7UCp(Pxt<_F(e#'
    'u&G&;4J_XvhiZ%QjCWXBtCSv>HqTKx6%SL9AC?{!w^l2%60Te)ntr6}T0^r3Js;6^^FZC!bmz36Ma3!0fm3DCeRGf2&r8)A-Had%|4s3lC}>8V'
    '9<pb;W2mHMo32~+?OM(GJ6Gl|$EEYdv;I!%`N}1?3jI)Xt5AbBs?=isW;{@Z{DToyh?kmWkOmFd>bbSZGIiSR9>Agkb=6lHz!o~WK7bYUE28WG'
    'Ch-#bb&WX%P=8s&ubBp;hEtUrZXBYsr6Wn~{uvl(9C}M9%u>bQM4O&(K5EwAnfQKTEFs;xC4O+vHNEby#dhys3K(IxPlzRQt7vCjm+i^Lt;+h!'
    '8V{&kS_?_5tu-jKNuw!OR?4L(m1240tdMisDm7}mD$%SR(rnUtv_*A<dAN3qMPzbEj2_xf{n1rs*7m5)4XMTZh{*8S5wmGykeK+AeWT&a^o>J6'
    'DRc6@WJ0=mQ+!c&%kK2UzNb55fl@m?{J9lb`!hpaJ3LKJO;+6osgHk?*t`Aw?W1OteplV-V>FM}H%lvz*W47%bmE)|t!|s8N2Sfu+Jn-QcJf%H'
    'PG(~?F5SK@K6UfouWXDyYjJDpbtVI4(c?Me<k2j5Wlma&gmnG7_~O3b6?mU#Zf{3>Is@<M7gwNeR}oPbCU4HTsfPPH?V;{mghYirQ1$=gmE=iz'
    'Bq2>ti_g8X<Siy|HGHjrBOa_%-CiNZVDrlj!@EK~zb`)Rz0c`@yDtAu^Qw<{SS1PXKxXAS-PdYfl|2)VTW<VXnAtqVJXOR#E7A@>Q;5f<@^n-;'
    '6v#F;8*nC`zZ*+Pk|cgO=@x~PE6iOD2eRHh6q4n^T<n|SeOe~k;MXk?eoexd^D(tfxrUhYE^SAlea$dkC)VEdS<yP(CN14|FB$Y66(`I3sPGP>'
    'NiE)~Sd^Q4vFrNejuNe9v>Iy7K0Iw8+Dc2=LM~d%@1L5M*=X85(d-jNofvh^*x{}GPH%oVU#FXnZiFoAv?tD9ogA?<vCS)knR>9EXNKd_eJRQ='
    'U7J#~?q=jTC%R4X$)eZ1`}W!14h0+Z=r*9IQSEP%gY{@m1l!>S(|30$E<Ly&mA+1uYwyMQ9sH<!|1UV-|NAe2F8}}l00000006k?q{Y~+sivjv'
    'liHE{%<1bkC5^9-x%dB{2>ADZ0000000000;ME}&yOr#I3NSJHSHeW>&xFelFMWFHm!rQL{psijiH}C#82&I(js0)z$J`45a4zd#jZ3em#g;qd'
    '=6$ou{Bgg|?vy`hXl3nT=^eStQ(j+loim<uwre0z=Dl=6x|<e{W1SG)0YJWpbKp<ThTAQ28oEDlC=mSd_*dL<PRD!hIH#s%zE5j5Yj35%IH&ee'
    'c_w^>>1@}aI=N0+&C;6A7%u-v=<ue%aHh<QKYuMDrPJa^DK|P!w4Gl%5Dn)@#2g6j6`YrF{sf5j`3If-&^4lKFnO<t2M*sKV>h@wu}Fid?=zmy'
    'gUEM=W%r$Vz@xnrm`V~c8)=^!cIeqVL;b$<-gMNA9OjG?>?lW^!?H~4{HT1^iBvp=RzN-~zYLA-`f_K++<7Bsbz;z{)bE<ip3Y29#-%?^M-9z$'
    '>ulCpfAu(fCE*M!Kbi6e9$Nd{J{h%b&Ddc*&ewW|AqG4ns>mKa8oYAs6TL;xopy5nYFv8zcJ#QzK(w6Uhk*l=f<FpzE;Y!+sh6E+g{g{|s`$!J'
    'Rh%2|S0~O)0K?ov%su?P<{n});l-Uy=#Bq>Ch!FS0000000000pBKmD;+1lGYU=J)A%9g6%7TzyQkE3DKx&1;LScSEDHL*Kp|(9=t1E@=tWu~G'
    '!ywL|Cd`p%E!v{>Z}WXwW6qyV$QCv1H~!);zfCmfiMqUPTJGV;8(ZIbFQ?=d=CZlD+)^c%UCu8pEBQP5!h9}QxUDG5isHPV@W%iDr@$8g00000'
    '00000TtHrrm6PW^Tkzih|Fggs00000000000DSq$i*X_SdNKV-C-$cENtPyQQj49A0w`3J{IcSW0$3_6X0y(?0`L9*e+Ya50000000000z{O%_'
    'I9*OU_xI<`0r2ks|4rZv000000000004@^W7@jI8z5fb0@BaV)07ffAf&'))


sqlite_only = pytest.mark.skipif(database.postgres is not None, reason="about the SQLite file")


@pytest.fixture
def store(tmp_path):
    return DatabaseManager(str(tmp_path / "test.db"))


@pytest.fixture
def old_file(tmp_path):
    file = tmp_path / "old.db"
    file.write_bytes(OLD_FILE)
    return str(file)


def sql(store, statement, *values):
    with closing(database.connect(store.db_path, rows=False)) as connection, connection:
        return [tuple(row) for row in connection.execute(statement, values)]


def count(store, table):
    return sql(store, f"SELECT COUNT(*) FROM {table}")[0][0]


# ------------------------------------------------------------------ the module

def test_the_shared_database_is_where_the_setting_says():
    assert DEFAULT_DB_PATH == os.environ["SOVEREIGN_DB_PATH"] == db.db_path
    assert Path(PROJECT_ROOT) == Path(__file__).resolve().parents[1]


def test_the_folder_is_created_and_opening_twice_keeps_the_data(tmp_path):
    file = str(tmp_path / "new" / "folder" / "test.db")
    DatabaseManager(file).create_session_with_id("one", "anna")
    again = DatabaseManager(file)
    again.initialize_database()
    assert again.session_exists("one")


def test_get_connection_gives_rows_by_name(store):
    store.create_session_with_id("one", "anna")
    with closing(store.get_connection()) as connection:
        assert connection.execute("SELECT user_id FROM sessions").fetchone()["user_id"] == "anna"


# ----------------------------------------------------------------------- chats

def test_sessions(store):
    first = store.create_session()
    second = store.create_session(user_id="anna")
    assert first != second and len(first) == 36
    assert store.create_session_with_id("mine", "anna") == "mine"
    assert store.create_session_with_id("mine", "ben") == "mine"  # an existing chat keeps its owner

    assert store.session_exists("mine") and not store.session_exists("other")
    assert store.get_session_owner("mine") == "anna"
    assert store.get_session_owner(first) is None and store.get_session_owner("other") is None
    assert store.session_belongs_to_user("mine", "anna") and not store.session_belongs_to_user("mine", "ben")
    assert not store.session_belongs_to_user("other", None)  # a missing chat belongs to nobody
    assert store.session_belongs_to_user(first, None)


def test_all_sessions_are_listed_by_their_last_activity(store):
    for name, owner in (("a", "anna"), ("b", "ben"), ("c", "anna")):
        store.create_session_with_id(name, owner)
    store.save_message("a", "assistant", "Welcome")
    store.save_message("a", "user", "First question")
    store.save_message("a", "user", "Second question")

    listed = store.get_all_sessions()
    assert [item["session_id"] for item in listed] == ["a", "c", "b"]
    assert set(listed[0]) == {"session_id", "created_at", "first_message", "last_activity"}
    assert listed[0]["first_message"] == "First question"
    assert listed[0]["last_activity"] == store.get_session_history("a")[-1]["timestamp"]
    assert listed[1]["first_message"] is None and listed[1]["last_activity"] is None
    assert [item["session_id"] for item in store.get_all_sessions(user_id="anna")] == ["a", "c"]
    assert [item["session_id"] for item in store.get_all_sessions(limit=1, user_id="anna")] == ["a"]
    assert store.get_all_sessions(user_id="") == []  # an empty name is not "everyone"


def test_messages(store):
    store.save_message("new", "user", "Grüße 'quoted' ; DROP TABLE messages")  # creates the chat, without an owner
    store.save_message("new", "assistant", "Hello", "qwen3:8b")
    store.save_message("new", "tool", None)
    store.save_message("other", "user", "Elsewhere")
    assert store.get_session_owner("new") is None and store.session_exists("new")

    history = store.get_session_history("new")
    assert [list(row) for row in history] == [["id", "role", "content", "model_used", "timestamp"]] * 3
    assert [(row["role"], row["content"], row["model_used"]) for row in history] == [
        ("user", "Grüße 'quoted' ; DROP TABLE messages", None), ("assistant", "Hello", "qwen3:8b"),
        ("tool", None, None)]
    assert datetime.fromisoformat(history[0]["timestamp"]).tzinfo is None  # local time, as the app shows it
    assert [row["role"] for row in store.get_session_history("new", limit=2)] == ["user", "assistant"]
    assert store.get_session_history("missing") == []

    assert store.get_recent_messages("new", limit=2) == [
        {"role": "assistant", "content": "Hello"}, {"role": "tool", "content": None}]
    assert store.get_recent_messages("missing") == []


def test_artifacts(store):
    first = store.register_artifact("new", "a.docx", "/w/a.docx", "word")  # creates the chat too
    second = store.register_artifact("new", "b.csv", "/w/b.csv", "csv")
    assert store.session_exists("new") and second > first
    rows = store.get_session_artifacts("new")
    assert [row["id"] for row in rows] == [first, second]
    assert list(rows[0]) == ["id", "session_id", "file_name", "file_path", "file_type", "created_at"]
    assert store.get_artifact_by_id(second) == rows[1]
    assert (rows[1]["file_name"], rows[1]["file_path"], rows[1]["file_type"]) == ("b.csv", "/w/b.csv", "csv")
    assert store.get_artifact_by_id(999) is None and store.get_session_artifacts("missing") == []


def test_cleanup_removes_only_this_users_old_chats(store):
    for name, owner in (("old", "anna"), ("fresh", "anna"), ("bens", "ben")):
        store.create_session_with_id(name, owner)
        store.save_message(name, "user", "text")
        store.register_artifact(name, "f", "/f", "csv")
    sql(store, "UPDATE sessions SET created_at = ? WHERE session_id != 'fresh'", OLD_TIME)

    assert store.cleanup_expired_sessions("anna", "30") == ["old"]
    assert not store.session_exists("old") and store.session_exists("fresh") and store.session_exists("bens")
    assert count(store, "messages") == count(store, "artifacts") == 2
    assert store.cleanup_expired_sessions("anna", 30) == []


# ----------------------------------------------------------------------- users

def test_users(store):
    assert store.count_users() == 0 and store.get_user("anna") is None and not store.user_exists("anna")
    store.create_user("anna", "Anna", "anna@example.com", "hash")
    assert store.count_users() == 1 and store.user_exists("anna")
    user = store.get_user("anna")
    assert datetime.fromisoformat(user.pop("created_at"))
    assert user == {
        "username": "anna", "name": "Anna", "email": "anna@example.com", "password_hash": "hash", "theme": "dark",
        "default_model": "auto", "default_temperature": 0.0, "default_num_ctx": 8192, "default_system_prompt": "",
        "default_landing_page": "chat", "session_retention_days": 30}
    with pytest.raises(sqlite3.IntegrityError):
        store.create_user("anna", "Someone else", "", "other")
    assert store.get_user("anna")["name"] == "Anna"


def test_ensure_user_never_replaces_a_password(store):
    store.ensure_user("anna", "Anna", "a@example.com")
    store.ensure_user("anna", "Ignored", "ignored@example.com")  # without a password nothing changes
    assert store.get_user("anna")["name"] == "Anna" and store.get_user("anna")["password_hash"] is None
    store.ensure_user("anna", "Anna B", "b@example.com", "first")
    store.ensure_user("anna", "Anna C", "c@example.com", "second")
    user = store.get_user("anna")
    assert (user["name"], user["email"], user["password_hash"]) == ("Anna C", "c@example.com", "first")


def test_settings_and_password(store):
    store.create_user("anna", "Anna", "a@example.com", "hash")
    changed = store.update_user_settings("anna", {
        "theme": "light", "default_num_ctx": 4096, "password_hash": "stolen", "username": "root",
        "theme = 'x' --": 1})  # names it does not know are ignored
    assert (changed["theme"], changed["default_num_ctx"]) == ("light", 4096)
    assert (changed["username"], changed["password_hash"]) == ("anna", "hash")
    assert store.update_user_settings("anna", {"email": "x"}) == store.get_user("anna") == changed
    assert store.update_user_settings("nobody", {"theme": "light"}) is None
    store.update_user_password("anna", "new")
    assert store.get_user("anna")["password_hash"] == "new"


# ------------------------------------------------------------ signed-in devices

def test_auth_sessions(store):
    store.create_auth_session("a" * 64, "anna", FUTURE, "Phone")
    store.create_auth_session("b" * 64, "anna", FUTURE)
    store.create_auth_session("c" * 64, "ben", FUTURE)
    assert store.get_auth_session("a" * 64) == {"username": "anna", "expires_at": FUTURE}
    assert store.get_auth_session("x" * 64) is None

    sql(store, "UPDATE auth_sessions SET last_seen_at = ?", OLD_TIME)
    store.touch_auth_session("a" * 64)
    devices = store.list_auth_sessions("anna")
    assert [row["token_hash"][0] for row in devices] == ["a", "b"]  # last seen first
    assert set(devices[0]) == {"token_hash", "device_name", "created_at", "last_seen_at", "expires_at"}
    assert (devices[0]["device_name"], devices[1]["device_name"]) == ("Phone", None)

    store.delete_auth_session("b" * 64)
    assert len(store.list_auth_sessions("anna")) == 1


@pytest.mark.parametrize("expires_at", [
    (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), "2020-01-01T00:00:00Z", "not a date"])
def test_an_expired_or_unreadable_auth_session_is_refused_and_deleted(store, expires_at):
    store.create_auth_session("a" * 64, "anna", expires_at)
    assert store.get_auth_session("a" * 64) is None
    assert store.list_auth_sessions("anna") == []


def test_a_device_is_revoked_by_the_start_of_its_hash_and_only_by_its_user(store):
    store.create_auth_session("a" * 64, "anna", FUTURE)
    store.create_auth_session("b" * 64, "ben", FUTURE)
    assert store.delete_auth_session_for_user("anna", "a" * 11) == 0  # too short to be sure
    assert store.delete_auth_session_for_user("anna", "b" * 16) == 0  # another user's device
    assert store.delete_auth_session_for_user("anna", "%aaaaaaaaaaaaX") == 0
    assert store.delete_auth_session_for_user("anna", "a" * 16) == 1
    assert store.list_auth_sessions("anna") == [] and len(store.list_auth_sessions("ben")) == 1


# ------------------------------------------------------------- logs and projects

def test_network_log(store):
    first = store.save_network_log(True, "OK", 0, False, "OPEN", 3, details={"ignored": 1})
    assert store.save_network_log(
        workbench_airgapped=False, workbench_status="X", workbench_external_count=1, system_airgapped=True,
        system_status="Y", system_external_count=0) == first + 1
    assert sql(store, """SELECT workbench_airgapped, workbench_status, workbench_external_socket_count,
        system_airgapped, system_status, system_external_socket_count
        FROM network_logs WHERE id = ?""", first) == [(1, "OK", 0, 0, "OPEN", 3)]


def test_projects(store):
    assert store.get_projects() == [] and store.get_projects(user_id="anna") == []
    first = store.create_project("Flat", "Papers", "anna")
    second = store.create_project("Shared")
    assert [row["id"] for row in store.get_projects()] == [second, first]
    [mine] = store.get_projects(user_id="anna")
    assert set(mine) == {"id", "name", "description", "created_at", "user_id"}
    assert (mine["name"], mine["description"], mine["user_id"]) == ("Flat", "Papers", "anna")
    assert store.get_projects()[0]["description"] == ""


# ------------------------------------------------------------ deleting an account

def test_deleting_an_account_removes_its_rows_and_nobody_elses(store):
    sharing, queue = Sharing(store.db_path), JobQueue(store.db_path, handler=None)
    Registry(store.db_path)
    for name in ("anna", "ben"):
        store.create_user(name, name, "", "hash")
        sharing.set_role(name, "guest")
        store.create_session_with_id(f"chat-{name}", name)
        store.save_message(f"chat-{name}", "user", "text")
        store.register_artifact(f"chat-{name}", "f", "/f", "csv")
        store.create_auth_session(name * 10, name, FUTURE)
        queue.submit(name, f"chat-{name}", "text", {})
        sql(store, "INSERT INTO tool_grants VALUES (?, 'read_file', 'read', 'anna', 0, NULL)", name)

    assert sharing.delete_account("ben") == {"session_ids": ["chat-ben"]}
    for table in ("users", "members", "sessions", "messages", "artifacts", "auth_sessions", "jobs", "tool_grants"):
        assert count(store, table) == 1, table
    assert store.get_session_history("chat-anna") and not store.user_exists("ben")
    assert store.get_auth_session("ben" * 10) is None


# ----------------------------------------------------------------- old databases

@sqlite_only
def test_a_database_from_the_first_version_opens_with_everything_in_it(old_file):
    tables = ("users", "members", "invites", "server_settings", "sessions", "messages", "artifacts", "auth_sessions",
              "network_logs", "projects", "jobs")

    def rows():
        with closing(sqlite3.connect(old_file)) as connection:
            return {table: connection.execute(f"SELECT * FROM {table}").fetchall() for table in tables}

    before = rows()
    store = DatabaseManager(old_file)
    assert rows() == before
    assert store.get_user("anna")["theme"] == "light" and store.get_user("ben")["password_hash"] == "hash-b"
    assert [row["content"] for row in store.get_session_history("chat-a")] == ["Grüße, what is the rent?", "900 euros"]
    assert store.get_session_artifacts("chat-a")[0]["file_name"] == "r.docx"
    assert store.get_auth_session("a" * 64)["username"] == "anna"
    assert store.get_projects("anna")[0]["name"] == "Flat"
    assert Sharing(old_file).settings()["privacy_mode"] == "team" and Sharing(old_file).member("ben")["role"] == "guest"
    assert JobQueue(old_file, handler=None).list("anna")[0]["prompt"] == "What is the rent?"

    store.save_message("chat-a", "user", "Thanks")  # and it goes on from there
    assert store.get_session_history("chat-a")[-1]["id"] == 4


@sqlite_only
def test_a_database_from_before_accounts_gets_the_missing_columns(tmp_path):
    file = str(tmp_path / "september.db")
    with closing(sqlite3.connect(file)) as connection, connection:
        connection.executescript(f"""
            CREATE TABLE sessions (session_id TEXT PRIMARY KEY, created_at TIMESTAMP);
            CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT);
            CREATE TABLE artifacts (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, file_name TEXT);
            CREATE TABLE network_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TIMESTAMP);
            CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, description TEXT, created_at TIMESTAMP);
            CREATE TABLE users (username TEXT PRIMARY KEY, name TEXT, email TEXT, created_at TIMESTAMP);
            CREATE TABLE auth_sessions (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
                                        expires_at TIMESTAMP NOT NULL, created_at TIMESTAMP NOT NULL);
            INSERT INTO sessions VALUES ('s', '{OLD_TIME}');
            INSERT INTO messages (session_id, role, content) VALUES ('s', 'user', 'Hello'), ('gone', 'user', 'Orphan');
            INSERT INTO projects VALUES (1, 'Old', '', '{OLD_TIME}');
            INSERT INTO users VALUES ('anna', 'Anna', '', '{OLD_TIME}');
            INSERT INTO auth_sessions VALUES ('{"a" * 64}', 'anna', '{FUTURE}', '{OLD_TIME}');
        """)
    store = DatabaseManager(file)
    assert store.get_session_owner("s") is None and store.get_session_history("s")[0]["model_used"] is None
    assert store.get_session_history("gone")[0]["content"] == "Orphan"
    assert store.get_user("anna")["theme"] == "dark" and store.get_user("anna")["session_retention_days"] == 30
    assert store.list_auth_sessions("anna")[0]["device_name"] is None
    assert store.get_projects()[0]["name"] == "Old"
    store.create_project("New", "", "anna")
    assert [row["name"] for row in store.get_projects("anna")] == ["New"]
    store.save_message("s", "assistant", "Hi", "m")
    store.register_artifact("s", "f", "/f", "csv")
    store.save_network_log(True, "OK", 0, True, "OK", 0)


# ------------------------------------------------------ schema and connections

@sqlite_only
def test_the_file_uses_a_write_ahead_log_and_knows_its_version(store, old_file):
    for manager in (store, DatabaseManager(old_file)):
        assert sql(manager, "PRAGMA journal_mode") == [("wal",)]
        assert sql(manager, "PRAGMA user_version") == [(len(MIGRATIONS),)]


def test_a_message_or_file_cannot_belong_to_a_chat_that_does_not_exist(store):
    with closing(store.get_connection()) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute("INSERT INTO messages (session_id, content) VALUES ('missing', 'text')")
    store.save_message("chat", "user", "text")
    with closing(store.get_connection()) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute("DELETE FROM sessions")


def test_a_newer_database_is_refused_and_left_alone(store):
    with closing(database.connect(store.db_path)) as connection, connection:
        database.set_version(connection, 999)
    with pytest.raises(RuntimeError, match="newer version"):
        DatabaseManager(store.db_path)
    with closing(database.connect(store.db_path)) as connection:
        assert database.get_version(connection) == 999


@sqlite_only
def test_a_migration_that_fails_leaves_the_file_as_it_was(old_file, monkeypatch):
    def broken(connection):
        connection.execute("CREATE TABLE half_done (id)")
        connection.execute("DELETE FROM messages")
        raise ValueError("stopped")

    monkeypatch.setattr("backend.db.MIGRATIONS", (*MIGRATIONS, broken))
    with pytest.raises(ValueError):
        DatabaseManager(old_file)
    monkeypatch.undo()
    store = DatabaseManager(old_file)
    assert len(store.get_session_history("chat-a")) == 2
    assert sql(store, "SELECT * FROM sqlite_master WHERE name = 'half_done'") == []


def test_wildcards_never_revoke_a_device(store):  # the first version removed all of the user's devices here
    store.create_auth_session("a" * 64, "anna", FUTURE)
    assert store.delete_auth_session_for_user("anna", "%" * 12) == 0
    assert store.delete_auth_session_for_user("anna", "_" * 64) == 0


def test_an_expiry_date_without_a_time_zone_is_refused(store):  # the first version raised TypeError
    store.create_auth_session("a" * 64, "anna", "2999-01-01T00:00:00")
    assert store.get_auth_session("a" * 64) is None


@sqlite_only
def test_deleted_text_is_overwritten(store):
    store.save_message("chat", "user", "very-secret-sentence " * 500)
    sql(store, "UPDATE sessions SET user_id = 'anna', created_at = ?", OLD_TIME)
    sql(store, "PRAGMA wal_checkpoint(TRUNCATE)")
    assert b"very-secret-sentence" in Path(store.db_path).read_bytes()
    store.cleanup_expired_sessions("anna", 1)
    sql(store, "PRAGMA wal_checkpoint(TRUNCATE)")
    assert b"very-secret-sentence" not in Path(store.db_path).read_bytes()


# -------------------------------------------------------- several writers at once

def run_threads(targets):
    errors = []

    def guarded(target):
        try:
            target()
        except Exception as error:  # a thread would swallow it
            errors.append(error)

    threads = [threading.Thread(target=guarded, args=(target,)) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not errors and not any(thread.is_alive() for thread in threads)


def test_several_threads_write_at_once(store):
    store.create_session_with_id("shared", "anna")

    def write(number):
        for index in range(10):
            store.save_message("shared", "user", f"{number}-{index}")
            store.get_all_sessions(user_id="anna")

    run_threads([lambda number=number: write(number) for number in range(6)])
    saved = [row["content"] for row in store.get_session_history("shared")]
    assert len(saved) == 60
    for number in range(6):  # nothing lost, and each writer's messages in the order it sent them
        assert [text for text in saved if text.startswith(f"{number}-")] == [f"{number}-{index}" for index in range(10)]


WRITER = """
import sys
from backend.db import db
sys.stdin.readline()
for index in range(20):
    db.save_message("shared", "user", f"{sys.argv[1]}-{index}")
"""


def test_two_processes_write_at_once(tmp_path):
    file = str(tmp_path / "test.db")
    environment = dict(os.environ, SOVEREIGN_DB_PATH=file)
    DatabaseManager(file).create_session_with_id("shared", "anna")
    children = [subprocess.Popen([sys.executable, "-c", WRITER, name], cwd=PROJECT_ROOT, env=environment,
                                 stdin=subprocess.PIPE) for name in ("one", "two")]
    for child in children:
        child.stdin.write(b"go\n")
        child.stdin.flush()
    for child in children:
        child.communicate(timeout=60)
        assert child.returncode == 0
    saved = [row["content"] for row in DatabaseManager(file).get_session_history("shared")]
    assert sorted(saved) == sorted(f"{name}-{index}" for name in ("one", "two") for index in range(20))


@sqlite_only
def test_two_processes_open_an_old_database_at_once(old_file):
    code = "import sys; sys.stdin.readline(); from backend.db import db; db.save_message('chat-a', 'user', 'x')"
    children = [subprocess.Popen([sys.executable, "-c", code], cwd=PROJECT_ROOT, stdin=subprocess.PIPE,
                                 env=dict(os.environ, SOVEREIGN_DB_PATH=old_file)) for _ in range(2)]
    for child in children:
        child.stdin.write(b"go\n")
        child.stdin.flush()
    for child in children:
        child.communicate(timeout=60)
        assert child.returncode == 0
    store = DatabaseManager(old_file)
    assert len(store.get_session_history("chat-a")) == 4
    assert sql(store, "PRAGMA user_version") == [(len(MIGRATIONS),)]
