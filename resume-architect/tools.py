from duckduckgo_search import DDGS

def web_search(query: str, max_results: int = 5) -> str:
    """Searches the web for information related to the query and returns a summary."""
    try:
        with DDGS() as ddgs:
            results = [r for r in ddgs.text(query, max_results=max_results)]
            if not results:
                return "No search results found."
            
            # Format results into a single string for the LLM
            formatted_results = "\n\n".join([f"Title: {r.get('title', 'No Title')}\nSnippet: {r.get('body', 'No snippet')}" for r in results])
            return formatted_results
    except Exception as e:
        return f"Error during web search: {str(e)}"
