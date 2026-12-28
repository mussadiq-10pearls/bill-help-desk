"""Streamlit application entry point for the Bill Helpdesk Assistant."""

from __future__ import annotations

import streamlit as st

from ui.components import render_app


def main() -> None:
    st.set_page_config(
        page_title="Bill Helpdesk Assistant",
        page_icon="⚡",
        layout="wide",
    )
    render_app()


if __name__ == "__main__":
    main()
