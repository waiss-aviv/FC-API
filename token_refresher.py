import streamlit as st
import requests
import os
import time
from dotenv import load_dotenv
from typing import Optional, Tuple, Dict, Any, List
import requests.exceptions
import json
import logging
import urllib3 
import urllib3.exceptions 
import pandas as pd 
from datetime import datetime, timedelta

# דיכוי אזהרות SSL/HTTPS לא מאומתות
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# --- 1. CONFIGURATION AND SECRETS LOADING ---
load_dotenv()
# מפתחות OAuth לריענון
OAUTH_TOKEN_URL = os.getenv("OAUTH_TOKEN_URL", "https://your.oauth.server/token")
REFRESH_TOKEN = os.getenv("REFRESH_TOKEN", "your_long_lived_refresh_token")
CLIENT_ID = os.getenv("CLIENT_ID", "your_client_id")
CLIENT_SECRET = os.getenv("CLIENT_SECRET", "your_client_secret")

# קבועים ל-API
DESCRIBE_USER_URL = "https://www.flightcircle.com/v1/api/pub/user/describe" 
LIST_USERS_URL_TEMPLATE = "https://www.flightcircle.com/v1/api/pub/users/{fbo_id}"


# -----------------------------
# Global State Management 
# -----------------------------

if 'access_token' not in st.session_state:
    st.session_state.access_token = "טרם נשלף"
if 'token_expiry' not in st.session_state:
    st.session_state.token_expiry = 0
if 'organization_name' not in st.session_state:
    st.session_state.organization_name = "UNKNOWN" 
if 'actual_fbo_id' not in st.session_state: 
    st.session_state.actual_fbo_id = "" 
if 'user_list_data' not in st.session_state:
    st.session_state.user_list_data = pd.DataFrame() 
if 'initial_run_complete' not in st.session_state: 
    st.session_state.initial_run_complete = False


# -----------------------------
# HELPER: DATA NORMALIZATION AND REORDERING
# -----------------------------

def normalize_user_data(user_data_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    ממיר עמודות עם רשימות או מילונים למחרוזות כדי למנוע כשל PyArrow.
    """
    normalized_list = []
    
    for user in user_data_list:
        new_user = user.copy()
        
        # 1. נרמול עמודות רשימה (כמו file_categories, files)
        list_cols = ['file_categories', 'files']
        for col in list_cols:
            if col in new_user:
                value = new_user[col]
                if isinstance(value, list):
                    new_user[col] = ", ".join(value) if col == 'file_categories' else f"{len(value)} קבצים"
                elif value is None:
                    new_user[col] = ""
        
        # 2. נרמול עמודות מילון (כמו custom_fields)
        if 'custom_fields' in new_user and isinstance(new_user['custom_fields'], dict):
            new_user['custom_fields'] = json.dumps(new_user['custom_fields'], ensure_ascii=False, indent=None)
            
        normalized_list.append(new_user)
        
    return normalized_list

def reorder_dataframe_for_rtl(data_list: List[Dict[str, Any]]) -> pd.DataFrame:
    """
    ממיר רשימת מילונים ל-DataFrame ומסדר את העמודות לפי סדר ה-RTL הרצוי.
    """
    if not data_list:
        return pd.DataFrame()

    df = pd.DataFrame(data_list)
    
    preferred_right_cols = [
        'CustomerID', 'UserID', 'FboID', 'id', 
        'first_name', 'last_name', 'email', 'phone', 'Status'
    ]
    
    final_cols = []
    
    for col in preferred_right_cols:
        if col in df.columns and col not in final_cols:
            final_cols.append(col)
            
    for col in df.columns:
        if col not in final_cols:
            final_cols.append(col)
            
    final_cols.reverse()
    
    final_cols = [col for col in final_cols if col in df.columns]

    return df[final_cols]


# -----------------------------
# HELPER: API FETCHERS
# -----------------------------

def flightcircle_api_call(endpoint_url: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]] | str:
    """מבצע קריאת GET מאומתת (עם פרמטרים) ומטפל בשגיאות."""
    
    if not st.session_state.actual_fbo_id or str(st.session_state.actual_fbo_id).startswith("ERROR"):
        return "ERROR: FboID not available. Please refresh token first."
    
    if st.session_state.access_token.startswith("ERROR") or time.time() >= st.session_state.token_expiry:
        return "ERROR: Access Token expired or invalid. Please refresh."

    fbo_id = st.session_state.actual_fbo_id 
    url = endpoint_url.format(fbo_id=fbo_id)

    headers = {
        "Authorization": f"Bearer {st.session_state.access_token}",
        "Accept": "application/json",
    }
    
    try:
        resp = requests.get(url, headers=headers, params=params, timeout=20, verify=False)
        resp.raise_for_status() 
        
        data = resp.json()
        
        if isinstance(data, dict) and data.get('data') and isinstance(data['data'], list):
            return data['data']
        elif isinstance(data, list):
            return data
        else:
            return "ERROR: API returned invalid structure."

    except requests.exceptions.RequestException as ex:
        return f"ERROR: API Request Failed: {ex}"

# -----------------------------
# FETCH FUNCTIONS
# -----------------------------

def fetch_user_list():
    raw_data = flightcircle_api_call(LIST_USERS_URL_TEMPLATE)
    if isinstance(raw_data, str) and raw_data.startswith("ERROR"):
        st.error(raw_data)
        st.session_state.user_list_data = pd.DataFrame()
    else:
        normalized_data = normalize_user_data(raw_data)
        df_reordered = reorder_dataframe_for_rtl(normalized_data)
        st.session_state.user_list_data = df_reordered
        st.success(f"✅ נמצאו {len(raw_data)} משתמשים במערכת.")


# -----------------------------
# HELPER: FETCH FboID FUNCTION 
# -----------------------------

def fetch_fbo_id_sync(access_token: str) -> Tuple[str | None, str | None]:
    """
    קורא ל-API של תיאור המשתמש ומוציא את OrganizationName.
    """
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }
    
    try:
        resp = requests.get(DESCRIBE_USER_URL, headers=headers, timeout=10, verify=False)
        resp.raise_for_status() 
        
        describe_data_list = resp.json()
        
        if isinstance(describe_data_list, list) and len(describe_data_list) > 0:
            user_info = describe_data_list[0] 
            
            org_name = user_info.get('OrganizationName') 
            fbo_id = user_info.get('FboID') 
            
            if org_name and fbo_id:
                st.session_state.actual_fbo_id = str(fbo_id)
                return str(org_name), str(fbo_id)
        
        return "ERROR: OrgName/FboID not found.", None

    except requests.exceptions.RequestException as ex:
        return f"ERROR: Describe API failed: {ex}", None


# -----------------------------
# CORE REFRESH FUNCTION
# -----------------------------

def refresh_token_sync(
    token_url: str, client_id: str, client_secret: str, refresh_token: str
) -> Tuple[bool, str]:
    """מבצע קריאת HTTP סינכרונית לריענון האסימון ומעדכן את Session State."""
    
    if not all([token_url, client_id, client_secret, refresh_token]):
        return False, "שגיאה: חסר משתנה סביבה קריטי."

    payload = {
        "grant_type": "refresh_token",
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
    }
    
    try:
        # --- תיקון SSL: הוספת verify=False כדי לעקוף את השגיאה ---
        resp = requests.post(token_url, data=payload, timeout=15, verify=False)
        resp.raise_for_status() 
        token_data = resp.json()
        
        access_token = token_data.get("access_token", "FETCH_FAILED")
        st.session_state.access_token = access_token
        
        expires_in = token_data.get("expires_in", 3600)
        st.session_state.token_expiry = time.time() + expires_in - 60
        
        org_name_result = "ERROR: Token fetch failed"
        fbo_id_result = ""
        
        if access_token != "FETCH_FAILED":
            org_name_result, fbo_id_result = fetch_fbo_id_sync(access_token)
            
        st.session_state.organization_name = org_name_result 
        st.session_state.actual_fbo_id = fbo_id_result 
        
        if str(org_name_result).startswith("ERROR"):
            return True, f"Token חולץ בהצלחה, אך כשל בשליפת Organization Name: {org_name_result}"
        else:
            return True, f"Token חולץ בהצלחה. שם ארגון: {org_name_result}, FboID: {fbo_id_result}"


    except requests.exceptions.RequestException as ex:
        st.session_state.access_token = f"ERROR: {ex}"
        st.session_state.token_expiry = 0
        return False, f"כשל בריענון: {ex}"


# -----------------------------
# AUTO-RUN LOGIC 
# -----------------------------

if 'initial_run_complete' not in st.session_state: 
    st.session_state.initial_run_complete = False

if st.session_state.access_token == "טרם נשלף" and not st.session_state.initial_run_complete:
    
    success, message = refresh_token_sync(
        OAUTH_TOKEN_URL, CLIENT_ID, CLIENT_SECRET, REFRESH_TOKEN
    )
    
    st.session_state.initial_run_complete = True
    
    if success:
        st.rerun() 


# -----------------------------
# STREAMLIT UI 
# -----------------------------

st.set_page_config(page_title="OAuth Token Refresher", layout="wide")

# --- CSS מותאם אישית ליישור לימין (RTL) ---
st.markdown("""
    <style>
        /* קוד ה-CSS המלא נשאר זהה */
        div[data-testid="stAppViewContainer"] { direction: rtl; }
        h1, h2, h3, h4, div[data-testid="stMarkdownContainer"] { text-align: right; }
        input[type="text"], textarea { direction: rtl; text-align: right; }
        div[data-testid="stButton"] { display: flex; justify-content: right; }
        div[data-testid="stDataFrame"] { direction: rtl; text-align: right; }
        table { direction: rtl; text-align: right; }
        th { text-align: right !important; }
    </style>
    """, unsafe_allow_html=True)
# --- סוף CSS ---

st.title("🔑 OAuth Token Refresher")
st.markdown("---")

# --- מדדים קריטיים ---
time_left = max(0, int(st.session_state.token_expiry - time.time()))
status_text = "תקף" if time_left > 0 else ("פג תוקף" if st.session_state.token_expiry != 0 else "טרם נשלף")

st.subheader("סטטוס נוכחי")

col1, col2, col3 = st.columns(3)
with col1:
    st.metric("Access Token Expires In", 
              value=f"{time_left} seconds")
with col2:
    st.metric("Status", status_text)
with col3:
    st.metric("Organization Name", st.session_state.organization_name) 

# --- כפתור ריענון ראשי ---
if st.button("🔄 רענן אסימון גישה (Access Token) & חלץ Organization Name"):
    # איפוס נתונים
    st.session_state.user_list_data = pd.DataFrame() 
    
    with st.spinner("מבצע קריאת OAuth לריענון אסימון ושליפת Organization Name..."):
        success, message = refresh_token_sync(
            OAUTH_TOKEN_URL, CLIENT_ID, CLIENT_SECRET, REFRESH_TOKEN
        )
        
        if success:
            st.success(message)
        else:
            st.error(message)

st.markdown("---")
st.subheader("פעולות API")

# --- כפתורי הפעולה ---
col_users, col_instructors, col_aircraft, col_transactions = st.columns(4)

with col_users:
    if st.button("👥 רשימת משתמשים (לטעינת שמות)"):
        if time_left > 10:
            fetch_user_list()
        else:
            st.warning("האסימון פג או עומד לפוג. אנא רענן תחילה.")

# --- הסרת כפתורים מיותרים ---
# (col_instructors, col_aircraft, col_transactions נמחקו)
# (טופס החיפוש נמחק)

# -----------------------------
# הצגת נתונים (מתחת לכפתורים)
# -----------------------------

if not st.session_state.user_list_data.empty:
    st.markdown("## נתוני משתמשים שהתקבלו:")
    st.dataframe(st.session_state.user_list_data)

# --- הסרת חלונות דיבוג ---
# (הוסרו החלונות שהציגו את ה-Token הגולמי)
