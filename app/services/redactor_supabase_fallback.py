from app.services.supabase_fallback import supabase_connection_fallback


def redactor_supabase_fallback(primary_url: str, fallback_url: str):
    return supabase_connection_fallback(primary_url, fallback_url, worker="redactor")
