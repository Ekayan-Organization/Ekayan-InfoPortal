# How to Add New Scrape Sources using AI

This guide explains how to use an AI agent (like Antigravity or Cursor) to add new websites to the Ekayan InfoPortal scraper.

### The Process
1. Open your AI Assistant in this repository folder.
2. Copy the exact prompt below.
3. Replace [INSERT URL HERE] with the website you want to scrape.
4. Paste the prompt into the AI and press Enter.
5. The AI will write the code. Click **Approve/Run** to accept the changes.
6. Once the AI pushes the code to GitHub, the live server will automatically update within 60 seconds.

---

### ?? The 'Magic Prompt' (Copy & Paste this)

> I need to add a new website to our scraper pipeline. 
> 
> **Target URL:** [INSERT URL HERE]
> 
> **Instructions:**
> 1. Analyze the structure of this URL.
> 2. Write a Python scraping function for it in \scraper.py\ (or a separate file if needed).
> 3. Use \cloudscraper\ or \BeautifulSoup\ to bypass any basic blocks.
> 4. Extract the relevant links (e.g., scholarships, fellowships, or jobs), their titles, and deadlines.
> 5. Integrate this new source into the main scraper pipeline so it runs automatically.
> 6. Test it locally to ensure it finds links.
> 7. Commit and push the changes to the \main\ branch.

