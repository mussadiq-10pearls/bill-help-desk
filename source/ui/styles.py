"""Streamlit CSS styles for the Bill Helpdesk Assistant."""

import streamlit as st


def inject_styles() -> None:
    st.markdown(
        """
        <style>
        :root {
            --accent: #38BDF8;
            --surface: #1E293B;
            --border: #334155;
            --text: #F8FAFC;
            --muted: #94A3B8;
        }
        .block-container {
            width: calc(100% - 2rem);
            max-width: 1440px;
            padding-top: 1.15rem;
            padding-bottom: 2rem;
            font-family: Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        }
        body, [class*="stApp"] {
            font-family: Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        }
        [data-testid="stHeader"] {
            background: transparent;
        }
        [data-testid="stToolbar"] {
            display: none;
        }
        [data-testid="stDecoration"] {
            display: none;
        }
        footer {
            display: none;
        }
        [data-testid="stSidebar"] {
            border-right: 1px solid var(--border);
        }
        [data-testid="stSidebar"] [data-testid="stVerticalBlock"] {
            gap: 0.65rem;
        }
        [data-testid="stMetric"] {
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 14px 16px 12px;
            box-shadow: 0 10px 24px rgba(2, 6, 23, 0.14);
            min-height: 104px;
        }
        [data-testid="stMetricLabel"] {
            color: var(--muted);
            font-size: 0.78rem;
            font-weight: 650;
            letter-spacing: 0.02em;
            text-transform: uppercase;
        }
        [data-testid="stMetricValue"] {
            color: var(--text);
            font-size: 1.45rem;
            font-weight: 750;
            letter-spacing: -0.02em;
        }
        [data-testid="stDataFrame"] {
            border: 1px solid var(--border);
            border-radius: 10px;
            overflow: hidden;
        }
        .app-header {
            display: flex;
            align-items: baseline;
            gap: 14px;
            margin: 0 0 0.7rem;
            padding-bottom: 0.65rem;
            border-bottom: 1px solid var(--border);
        }
        .app-header h1 {
            margin: 0;
            color: var(--text);
            font-size: 1.48rem;
            line-height: 1.15;
            letter-spacing: -0.02em;
        }
        .app-header p {
            margin: 0;
            color: var(--muted);
            font-size: 0.84rem;
        }
        .app-header-row {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 16px;
        }
        .aggregate-pills {
            display: flex;
            align-items: center;
            justify-content: flex-end;
            gap: 8px;
            flex-wrap: wrap;
        }
        .aggregate-pill {
            display: inline-flex;
            align-items: center;
            min-height: 30px;
            padding: 5px 10px;
            border: 1px solid var(--border);
            border-radius: 999px;
            background: #111827;
            color: #CBD5E1;
            font-size: 0.76rem;
            font-weight: 700;
            white-space: nowrap;
        }
        .aggregate-pill strong {
            margin-left: 5px;
            color: var(--text);
        }
        [data-baseweb="tab-list"] {
            gap: 6px;
            border-bottom: 0;
            background: #111827;
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 5px;
            width: fit-content;
        }
        [data-baseweb="tab"] {
            height: 38px;
            border: 0;
            border-radius: 8px;
            padding: 0 14px;
            color: #94A3B8;
            font-weight: 700;
        }
        [aria-selected="true"][data-baseweb="tab"] {
            background: #1E293B;
            color: #F8FAFC;
            box-shadow: inset 0 0 0 1px #334155;
        }
        [data-baseweb="tab-highlight"] {
            display: none;
        }
        [data-baseweb="tab-border"] {
            display: none;
        }
        [data-testid="stRadio"] {
            width: fit-content;
            max-width: 100%;
            background: #111827;
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 5px;
        }
        [data-testid="stRadio"] [role="radiogroup"] {
            gap: 6px;
        }
        [data-testid="stRadio"] label {
            min-height: 38px;
            margin: 0;
            padding: 8px 13px;
            border-radius: 8px;
            color: #94A3B8;
            font-size: 0.88rem;
            font-weight: 700;
            cursor: pointer;
        }
        [data-testid="stRadio"] label:has(input:checked) {
            background: #1E293B;
            color: #F8FAFC;
            box-shadow: inset 0 0 0 1px #334155;
        }
        [data-testid="stRadio"] label > div:first-child {
            display: none;
        }
        [data-testid="stImage"] {
            max-height: 650px;
            border: 1px solid var(--border);
            border-radius: 12px;
            background: #111827;
            padding: 8px;
            box-shadow: 0 12px 28px rgba(2, 6, 23, 0.18);
            overflow: hidden;
        }
        [data-testid="stImage"] img {
            max-height: 632px;
            object-fit: contain;
        }
        .detail-card,
        .bill-check-card {
            background: var(--surface);
            border: 1px solid var(--border);
            border-radius: 12px;
            box-shadow: 0 10px 24px rgba(2, 6, 23, 0.12);
            overflow: hidden;
        }
        .detail-card {
            margin: 0.2rem 0 1rem;
            padding: 8px 12px;
        }
        .detail-grid {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
        }
        .detail-item {
            display: grid;
            grid-template-columns: minmax(120px, 42%) minmax(0, 1fr);
            align-items: center;
            min-height: 40px;
            padding: 6px 8px;
            border-bottom: 1px solid rgba(51, 65, 85, 0.72);
        }
        .detail-item:nth-last-child(-n+2) {
            border-bottom: 0;
        }
        .detail-item:nth-child(odd) {
            border-right: 1px solid rgba(51, 65, 85, 0.72);
        }
        .detail-label {
            color: var(--muted);
            font-size: 0.78rem;
            font-weight: 650;
        }
        .detail-value {
            color: var(--text);
            font-size: 0.86rem;
            font-weight: 650;
            text-align: right;
            overflow-wrap: anywhere;
        }
        .bill-check-card {
            margin-top: 0.35rem;
        }
        .bill-check-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.82rem;
        }
        .bill-check-table th {
            color: var(--muted);
            background: rgba(15, 23, 42, 0.42);
            font-size: 0.72rem;
            font-weight: 700;
            letter-spacing: 0.03em;
            text-transform: uppercase;
        }
        .bill-check-table th,
        .bill-check-table td {
            padding: 9px 10px;
            border-bottom: 1px solid rgba(51, 65, 85, 0.72);
        }
        .bill-check-table tbody tr:last-child td {
            border-bottom: 0;
        }
        .bill-check-table .numeric,
        .bill-check-table th.numeric {
            text-align: right;
            font-variant-numeric: tabular-nums;
        }
        .check-name,
        .check-explanation {
            color: var(--text);
        }
        .status-badge {
            display: inline-block;
            min-width: 68px;
            padding: 4px 9px;
            border-radius: 999px;
            text-align: center;
            font-size: 0.72rem;
            font-weight: 750;
            white-space: nowrap;
        }
        .status-green {
            color: #86EFAC;
            background: rgba(34, 197, 94, 0.16);
            border: 1px solid rgba(74, 222, 128, 0.24);
        }
        .status-amber {
            color: #FCD34D;
            background: rgba(245, 158, 11, 0.16);
            border: 1px solid rgba(251, 191, 36, 0.24);
        }
        .status-gray {
            color: #CBD5E1;
            background: rgba(148, 163, 184, 0.14);
            border: 1px solid rgba(148, 163, 184, 0.22);
        }
        @media (max-width: 700px) {
            .app-header {
                display: block;
            }
            .detail-grid {
                grid-template-columns: 1fr;
            }
            .detail-item:nth-child(odd) {
                border-right: 0;
            }
            .detail-item:nth-last-child(-n+2) {
                border-bottom: 1px solid rgba(51, 65, 85, 0.72);
            }
            .detail-item:last-child {
                border-bottom: 0;
            }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
