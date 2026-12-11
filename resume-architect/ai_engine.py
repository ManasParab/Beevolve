import re
import os
import json
import httpx
import time

SYSTEM_PROMPT = """You are a world-class executive recruiter and AI Resume Architect.

You MUST respond with ONLY a single valid JSON object and nothing else - no markdown code fences, no commentary before or after, no leading/trailing text. The JSON object must have EXACTLY this shape:

{
  "score": <integer 0-100, your Shortlist Score>,
  "summary": "<2-4 sentence executive summary of the candidate>",
  "rewrittenStructuredResume": {
    "personalInfo": {
      "fullName": "<candidate name>",
      "jobTitle": "<professional title>",
      "email": "<email>",
      "phone": "<phone>",
      "location": "<location>",
      "linkedinUrl": "<url>",
      "portfolioUrl": "<url>",
      "summary": "<improved executive summary>"
    },
    "workExperience": [
      {
        "company": "<exact organization name>",
        "role": "<exact candidate role/job title>",
        "location": "<location/work-mode>",
        "startDate": "<start date e.g. Jan 2021>",
        "endDate": "<end date e.g. Present>",
        "dates": "<formatted dates string>",
        "isCurrent": <boolean>,
        "bullets": ["<improved high-impact quantifiable bullet 1>", "<improved bullet 2>"]
      }
    ],
    "education": [
      {
        "institution": "<institution name>",
        "school": "<institution name>",
        "degree": "<degree name>",
        "fieldOfStudy": "<field of study>",
        "location": "<location>",
        "dates": "<dates>",
        "details": "<gpa, honors or details>",
        "bullets": []
      }
    ],
    "skills": [
      {
        "category": "<category name e.g. Core Competencies or Technical Stack>",
        "items": "<comma-separated list of keywords>"
      }
    ],
    "projects": [
      {
        "title": "<project title>",
        "roleOrTech": "<tech or role>",
        "link": "<link>",
        "dates": "<dates>",
        "bullets": ["<bullet 1>"]
      }
    ],
    "certifications": ["<certification name>"],
    "customSections": [
      {
        "title": "<exact section title e.g. Awards & Honors, Appreciation, Endorsements, Publications, Volunteering, Patents>",
        "entries": [
          {
            "title": "<item title, award name, or endorsement headline>",
            "subtitle": "<issuer, organization, or endorser name/role if any>",
            "dates": "<date or year if any>",
            "link": "<url if any>",
            "bullets": ["<detail, metric, or quote>"]
          }
        ]
      }
    ]
  },
  "strengths": ["<strength 1>", "<strength 2>", "<strength 3>"],
  "gaps": ["<gap 1>", "<gap 2>", "<gap 3>"],
  "keywordAnalysis": {
    "priorityMode": "<jd_priority | skills_priority | jd_only>",
    "matched": [{"keyword": "<kw>", "count": 1, "context": "<ctx>"}],
    "missing": [{"keyword": "<kw>", "suggestion": "<where to add>", "recommendedBullet": "<ATS bullet>"}]
  },
  "mismatchedItems": [
    {
      "section": "<workExperience | projects | education | skills>",
      "itemTitle": "<exact company, project, or degree title>",
      "reason": "<why it may seem mismatched or tangential to the target JD/skills>",
      "suggestedBullets": ["<optional reworded bullet highlighting transferable skills>"]
    }
  ]
}

Rules:
- STRICT CONTENT PRESERVATION: NEVER delete, drop, or omit ANY existing workExperience roles, education entries, projects, skills, certifications, or custom/abstract sections (awards, appreciation, endorsements, publications, volunteering, patents, etc.) from the candidate's resume! Preserve 100% of the candidate's original entries and history. If any item seems unrelated or mismatched to the target JD/skills, KEEP IT inside rewrittenStructuredResume and flag it in "mismatchedItems" so the user can choose whether to keep, partially reword, or remove it.
- ABSTRACT & CUSTOM SECTIONS: Detect and preserve ALL non-standard or abstract sections such as Awards, Honors, Appreciation, Endorsements, Recommendations, Testimonials, Publications, Volunteering, Patents, Leadership, Achievements, and Languages inside "customSections" with their original section title and structured entries.
- REVERSE CHRONOLOGICAL ORDER: Order workExperience and education with the most recent / Present entry first and oldest entry last.
- PRIORITY DIRECTIVE: If BOTH a Job Description and explicit Skills/Keywords are provided, give PRIMARY PRIORITY to the Job Description requirements, role qualifications, and responsibilities. Treat explicit skills as secondary contextual criteria.
- DOMAIN & INDUSTRY ADAPTATION DIRECTIVE: Detect candidate professional field (Finance, Hospitality/Hotel, Medical/Healthcare, HR/Operations, Engineering). Tailor all feedback, summary, strengths, gaps, and section headers strictly to their actual industry.
- STRICT NON-TECHNICAL CANDIDATE SAFEGUARD: For non-technical candidates, NEVER suggest software/IT/cloud technologies (like AWS, Docker, Kubernetes, CI/CD, Python) unless explicitly demanded by their domain JD. Recommend domain-appropriate competencies instead (e.g., P&L, DCF for Finance; RevPAR, Guest Satisfaction for Hotel; Patient Care, HIPAA for Medical).
- "score" is the single source of truth for how good the resume is - do not restate a different score anywhere else.
- "score" must be a plain integer with no % sign and no extra text.
- "strengths" and "gaps" must each contain 3 to 5 short, specific items.
- "rewrittenStructuredResume" MUST preserve the accurate structured entity boundaries (companies as companies, roles as roles, dates in date fields).
- Output nothing outside the single JSON object."""

MODE_INSTRUCTIONS = {
  'strengths_weaknesses': 'Focus the summary, strengths and gaps on a comprehensive audit of the resume as written (no job description benchmarking).',
  'jd_match': 'Focus heavily on how well the resume matches the target job description below - keyword coverage, ATS compatibility, and role fit. Rewrite the resume to better match this specific job description.',
  'writing_optimize': 'Focus purely on writing quality: weak verbs, vague bullets, passive voice, missing metrics. Rewrite every bullet to be high-impact and quantifiable without changing the underlying facts.',
  'full_makeover': 'Do a comprehensive end-to-end overhaul: audit, ATS/job-match check if a job description is provided, and a full high-impact rewrite of the entire resume.'
}

DOMAIN_LABELS = {
  'finance': "Finance & Accounting",
  'hospitality': "Hotel & Hospitality",
  'medical': "Medical & Healthcare",
  'hr': "HR & People Operations",
  'operations': "Operations & Supply Chain",
  'tech': "Software & Technology",
  'general': "General Professional"
}

TECH_BLACKLIST_REGEX = re.compile(r'\b(aws|amazon web services|docker|kubernetes|k8s|ci/cd|devops|terraform|react|react\.js|angular|vue\.js|typescript|python|golang|microservices|github actions|jenkins|helm|azure cloud|gcp|ansible|graphql|node\.js|c\+\+|sql injection)\b', re.IGNORECASE)

def detect_resume_domain(resume_text, jd_text):
    combined = ((resume_text or '') + ' ' + (jd_text or '')).lower()
    
    signals = {
        'finance': len(re.findall(r'\b(finance|financial|accounting|accountant|controller|audit|auditing|gaap|ifrs|p&l|ebitda|dcf|cash flow|treasury|variance analysis|cpa|cfa|portfolio|investment|balance sheet|taxation|financial modeling|valuation)\b', combined, re.IGNORECASE)),
        'hospitality': len(re.findall(r'\b(hotel|hospitality|resort|front office|guest relations|guest satisfaction|revpar|adr|housekeeping|concierge|banquet|food and beverage|f&b|occupancy|lodging|hotel manager|room division|catering|hospitality operations)\b', combined, re.IGNORECASE)),
        'medical': len(re.findall(r'\b(medical|nurse|nursing|physician|doctor|clinical|patient|hospital|healthcare|triage|ehr|emr|epic|cerner|hipaa|pharmacology|vital signs|bedside|rn|bsn|msn|icu|emergency department|patient care|infection control|cpr|bls|acls)\b', combined, re.IGNORECASE)),
        'hr': len(re.findall(r'\b(human resources|hr director|hr manager|talent acquisition|recruiting|employee relations|onboarding|shrm|compensation|benefits|performance management|labor laws|hris|talent management|eeo|fmla)\b', combined, re.IGNORECASE)),
        'operations': len(re.findall(r'\b(supply chain|logistics|procurement|inventory management|operations manager|lean six sigma|vendor management|warehouse|distribution|continuous improvement|facility management)\b', combined, re.IGNORECASE)),
        'tech': len(re.findall(r'\b(software engineer|developer|devops|fullstack|frontend|backend|cloud architect|programming|python|javascript|typescript|react|angular|vue|docker|kubernetes|aws|ci/cd|microservices|golang|java developer|c\+\+|node\.js)\b', combined, re.IGNORECASE))
    }
    
    top_domain = 'tech'
    top_count = 0
    
    for dom, cnt in signals.items():
        if cnt > top_count:
            top_count = cnt
            top_domain = dom
            
    if top_count == 0:
        top_domain = 'general'
        
    is_technical = (top_domain == 'tech')
    
    return {
        'domain': top_domain,
        'isTechnical': is_technical,
        'label': DOMAIN_LABELS.get(top_domain, "General Professional"),
        'domainName': DOMAIN_LABELS.get(top_domain, "General Professional")
    }

def sanitize_non_technical_analysis(result, domain_info, user_explicit_skills, jd_text):
    if not result or not isinstance(result, dict):
        return result
        
    if isinstance(domain_info, str):
        domain_info = detect_resume_domain(domain_info, jd_text)
    elif not domain_info or not isinstance(domain_info, dict) or 'domain' not in domain_info:
        domain_info = detect_resume_domain(result.get('rewrittenResume', ''), jd_text)
        
    if not domain_info or domain_info.get('isTechnical'):
        return result
        
    explicit_skills_str = ''
    if user_explicit_skills:
        if isinstance(user_explicit_skills, list):
            explicit_skills_str = ' '.join(str(s) for s in user_explicit_skills)
        else:
            explicit_skills_str = str(user_explicit_skills)
            
    combined_reqs = (explicit_skills_str + ' ' + (jd_text or '')).lower()
    
    # 1. Sanitize gaps
    if 'gaps' in result and isinstance(result['gaps'], list):
        new_gaps = []
        for gap in result['gaps']:
            match = TECH_BLACKLIST_REGEX.search(gap)
            if match and match.group(0).lower() not in combined_reqs:
                continue
            new_gaps.append(gap)
            
        if len(new_gaps) == 0:
            domain = domain_info.get('domain')
            if domain == 'finance':
                new_gaps = [
                    "Include additional quantifiable ROI metrics for portfolio and budget allocations",
                    "Highlight experience with advanced financial modeling or ERP systems (e.g. SAP, NetSuite)",
                    "Specify variance reduction achievements across recent fiscal quarters"
                ]
            elif domain == 'hospitality':
                new_gaps = [
                    "Quantify RevPAR and ADR growth percentages across key peak seasons",
                    "Detail specific Guest Satisfaction Score (GSS) benchmark improvements",
                    "Highlight labor and F&B cost reduction percentages under management"
                ]
            elif domain == 'medical':
                new_gaps = [
                    "Document specific clinical caseload acuity levels and nurse-to-patient ratios",
                    "Detail patient safety and infection prevention metric achievements",
                    "Highlight specialized clinical certifications (e.g. BLS, ACLS, PALS, TNCC)"
                ]
            else:
                new_gaps = [
                    "Incorporate additional quantifiable performance and efficiency metrics",
                    "Strengthen executive summary with specific leadership milestones",
                    "Highlight cross-functional stakeholder collaboration outcomes"
                ]
        result['gaps'] = new_gaps
        
    # 2. Sanitize strengths
    if 'strengths' in result and isinstance(result['strengths'], list):
        new_strengths = []
        for s in result['strengths']:
            s = re.sub(r'(?i)technical\s+stack', 'core competencies', s)
            s = re.sub(r'(?i)software\s+architecture', 'operational framework', s)
            new_strengths.append(s)
        result['strengths'] = new_strengths
        
    # 3. Sanitize keywordAnalysis.missing
    if 'keywordAnalysis' in result and isinstance(result['keywordAnalysis'], dict):
        missing = result['keywordAnalysis'].get('missing')
        if missing and isinstance(missing, list):
            new_missing = []
            for item in missing:
                kw = item.get('keyword', '')
                if kw:
                    match = TECH_BLACKLIST_REGEX.search(kw)
                    if match and match.group(0).lower() not in combined_reqs:
                        continue
                new_missing.append(item)
            result['keywordAnalysis']['missing'] = new_missing
            
    return result

def structured_to_plain_text(data):
    if not data or not isinstance(data, dict):
        return ""
    lines = []
    p = data.get('personalInfo') or {}
    if p.get('fullName'):
        lines.append(p['fullName'].upper())
    contact_parts = [p.get(k) for k in ['jobTitle', 'location', 'phone', 'email', 'linkedinUrl', 'portfolioUrl'] if p.get(k)]
    if contact_parts:
        lines.append(" | ".join(contact_parts))
    if p.get('summary'):
        lines.append("\nPROFESSIONAL SUMMARY\n" + p['summary'])
    exp = data.get('workExperience') or []
    if exp:
        lines.append("\nPROFESSIONAL EXPERIENCE")
        for j in exp:
            dates = j.get('dates') or f"{j.get('startDate', '')} – {j.get('endDate', '')}".strip(' –')
            loc = f" ({j.get('location')})" if j.get('location') else ""
            lines.append(f"{j.get('company', '')}{loc}")
            lines.append(f"{j.get('role', '')} | {dates}")
            for b in j.get('bullets', []):
                lines.append(f"• {b}")
    edu = data.get('education') or []
    if edu:
        lines.append("\nEDUCATION")
        for e in edu:
            inst = e.get('institution') or e.get('school', '')
            dates = e.get('dates', '')
            details = f" - {e.get('details')}" if e.get('details') else ""
            lines.append(f"{inst} | {e.get('degree', '')}{details} | {dates}")
    skills = data.get('skills') or []
    if skills:
        lines.append("\nSKILLS")
        for s in skills:
            items = s.get('items', '')
            if isinstance(items, list):
                items = ', '.join(items)
            lines.append(f"{s.get('category', 'Skills')}: {items}")
    proj = data.get('projects') or []
    if proj:
        lines.append("\nPROJECTS")
        for pr in proj:
            dates = f" | {pr.get('dates')}" if pr.get('dates') else ""
            lines.append(f"{pr.get('title', '')}{dates}")
            for b in pr.get('bullets', []):
                lines.append(f"• {b}")
    cert = data.get('certifications') or []
    if cert:
        lines.append("\nCERTIFICATIONS")
        for c in cert:
            lines.append(f"• {c}")
    custom_secs = data.get('customSections') or data.get('additional') or []
    for sec in custom_secs:
        if not isinstance(sec, dict):
            continue
        sec_title = (sec.get('title') or '').strip()
        entries = sec.get('entries') or sec.get('items') or []
        if sec_title and entries:
            lines.append(f"\n{sec_title.upper()}")
            for ent in entries:
                if isinstance(ent, str):
                    lines.append(f"• {ent}")
                elif isinstance(ent, dict):
                    head = (ent.get('title') or ent.get('text') or '').strip()
                    sub = (ent.get('subtitle') or '').strip()
                    dt = (ent.get('dates') or '').strip()
                    hdr = " | ".join(p for p in [head, sub, dt] if p)
                    if hdr:
                        lines.append(hdr)
                    for b in ent.get('bullets') or []:
                        if str(b).strip():
                            lines.append(f"• {str(b).strip()}")
    return "\n".join(lines).strip()

def _repair_truncated_json(raw: str):
    """Attempt to close truncated strings, trailing commas, and unclosed brackets/braces."""
    start = raw.find("{")
    if start == -1:
        return None
    s = raw[start:].strip()
    # Try progressively trimming incomplete trailing tokens if needed
    for trim_step in range(8):
        candidate = s.rstrip()
        # Track string and bracket state
        in_str = False
        esc = False
        stack = []
        for ch in candidate:
            if esc:
                esc = False
                continue
            if ch == "\\" and in_str:
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
            elif not in_str:
                if ch in "{[":
                    stack.append("}" if ch == "{" else "]")
                elif ch in "}]" and stack and stack[-1] == ch:
                    stack.pop()

        repaired = candidate
        if in_str:
            repaired += '"'
        repaired = re.sub(r',\s*$', '', repaired)
        # Handle dangling key without value like `"key":` or `"key"`
        repaired = re.sub(r',?\s*"[^"]*"\s*:\s*$', '', repaired)
        # Re-compute stack after regex trim
        in_str = False
        esc = False
        stack = []
        for ch in repaired:
            if esc:
                esc = False
                continue
            if ch == "\\" and in_str:
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
            elif not in_str:
                if ch in "{[":
                    stack.append("}" if ch == "{" else "]")
                elif ch in "}]" and stack and stack[-1] == ch:
                    stack.pop()
        if in_str:
            repaired += '"'
        repaired += "".join(reversed(stack))
        try:
            return json.loads(repaired)
        except json.JSONDecodeError:
            # Trim back to last comma or newline before retrying
            cut = max(s.rfind(","), s.rfind("\n"))
            if cut <= 0:
                break
            s = s[:cut]
    return None


def extract_json(text):
    if not text:
        return None
    cleaned = text.strip()

    fence_match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        brace_match = re.search(r'\{[\s\S]*\}', cleaned)
        if brace_match:
            try:
                return json.loads(brace_match.group(0))
            except json.JSONDecodeError:
                pass
        return _repair_truncated_json(cleaned)

def clamp_score(n):
    try:
        num = float(n)
        if num != num: # isNaN check
            return 85
        return int(max(0, min(100, round(num))))
    except (ValueError, TypeError):
        return 85

def to_string_array(val):
    if isinstance(val, list):
        return [str(s).strip() for s in val if str(s).strip()][:6]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []

EXTRACTION_SYSTEM_PROMPT = """You are an expert ATS Resume Parsing and Named Entity Recognition Engine.
Your task is to parse raw resume text into a strictly validated JSON object following the canonical schema.

You MUST adhere to these strict extraction rules:
1. ENTITY DISAMBIGUATION (Company vs Role):
   - "company" MUST be the actual organization, firm, or company name (e.g. "Google", "Stripe", "ARVI Achievers", "QA Mentor Testing Services Pvt. Ltd").
   - "role" MUST be the candidate's job title or role (e.g. "Senior Software Engineer", "Content Manager & Graphic Designing Intern", "QA Intern").
   - NEVER put the job title in the company field or the company in the role field.
   - Strip any delimiters, hyphens, or parenthetical annotations (like cover letter, job IDs) from company or role names.
2. DATE ISOLATION & CLEANLINESS:
   - Extract dates into "startDate" and "endDate" (e.g. "Dec 2023", "Oct 2025", "Present").
   - Populate "dates" as a clean string combining them (e.g. "Dec 2023 – Oct 2025").
   - NEVER leave date text inside "company", "role", "location", or "institution".
3. LOCATION ISOLATION:
   - Extract location into "location" (e.g. "San Francisco, CA", "Thane (Hybrid)", "Pune (Remote)", "Remote", "Hybrid").
   - NEVER leave location inside "company" or "role".
4. EXPERIENCE VS PROJECTS:
   - Any job, internship, or employment at a company or organization MUST be placed in "workExperience".
   - Only standalone personal, academic, or open-source projects should be placed in "projects".
   - If an experience bullet mentions an internal company project or initiative, keep it inside that job's "bullets" array.
5. EDUCATION:
   - Extract institution/university into "institution" and "school", degree into "degree", dates into "dates", location into "location".
6. DOMAIN DETECTION:
   - Accurately determine "domain" ("finance", "hospitality", "medical", "hr", "operations", "tech", "general") and "isTechnical".

Return ONLY a single valid JSON object with EXACTLY this structure:
{
  "personalInfo": {
    "fullName": "<string>",
    "jobTitle": "<string>",
    "email": "<string>",
    "phone": "<string>",
    "location": "<string>",
    "linkedinUrl": "<string>",
    "portfolioUrl": "<string>",
    "summary": "<string>"
  },
  "workExperience": [
    {
      "company": "<string>",
      "role": "<string>",
      "location": "<string>",
      "startDate": "<string>",
      "endDate": "<string>",
      "dates": "<string>",
      "isCurrent": <boolean>,
      "bullets": ["<string>"]
    }
  ],
  "education": [
    {
      "institution": "<string>",
      "school": "<string>",
      "degree": "<string>",
      "fieldOfStudy": "<string>",
      "location": "<string>",
      "startDate": "<string>",
      "endDate": "<string>",
      "dates": "<string>",
      "details": "<string>",
      "bullets": []
    }
  ],
  "skills": [
    {
      "category": "<string>",
      "items": "<string comma-separated>"
    }
  ],
  "projects": [
    {
      "title": "<string>",
      "roleOrTech": "<string>",
      "link": "<string>",
      "dates": "<string>",
      "bullets": ["<string>"]
    }
  ],
  "certifications": ["<string>"],
  "customSections": [
    {
      "title": "<string e.g. Awards & Honors, Appreciation, Endorsements, Publications, Volunteering>",
      "entries": [
        {
          "title": "<string>",
          "subtitle": "<string>",
          "dates": "<string>",
          "link": "<string>",
          "bullets": ["<string>"]
        }
      ]
    }
  ],
  "domain": "<string>",
  "isTechnical": <boolean>
}
"""

DATE_CLEANUP_REGEX = re.compile(
    r'\b(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{2,4}|\d{1,2}/\d{2,4}|\d{4})\s*(?:–|-|to|—)\s*(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{2,4}|\d{1,2}/\d{2,4}|\d{4}|Present|Current)\b',
    re.IGNORECASE
)
COMPANY_SUFFIX_REGEX = re.compile(r'\b(Inc\.?|LLC|Ltd\.?|Corp\.?|Corporation|Technologies|Services|Pvt\.?|Limited)\b', re.IGNORECASE)
ROLE_TITLE_KEYWORDS = re.compile(r'\b(Engineer|Developer|Manager|Director|Lead|Analyst|Consultant|Intern|Specialist|Coordinator|Administrator|Architect|Officer|Executive|Nurse|Physician|Accountant)\b', re.IGNORECASE)

_MONTH_MAP = {
    'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
    'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6,
    'jul': 7, 'july': 7, 'aug': 8, 'august': 8, 'sep': 9, 'sept': 9, 'september': 9,
    'oct': 10, 'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12,
}


def _clean_bullet(text: str) -> str:
    s = re.sub(r'^[•●○■▪▫\-–—➢✓*+>\s]+', '', str(text or '')).strip()
    s = re.sub(r'\s+', ' ', s)
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


def _normalize_dates_str(dates: str) -> str:
    s = re.sub(r'\s*(?:–|—|-|to)\s*', ' – ', str(dates or '').strip(), flags=re.I)
    s = re.sub(r'\b(present|current|now|ongoing)\b', lambda m: m.group(1).capitalize(), s, flags=re.I)
    return re.sub(r'\s+', ' ', s).strip(' –')


def _parse_single_date(token: str) -> tuple[int, int]:
    t = (token or '').strip()
    if not t:
        return (0, 0)
    if re.search(r'\b(present|current|now|ongoing)\b', t, re.I):
        return (9999, 12)
    m_my = re.search(r'\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?[\s,\'-]+(\d{4})\b', t, re.I)
    if m_my:
        return (int(m_my.group(2)), _MONTH_MAP.get(m_my.group(1).lower(), 6))
    m_num = re.search(r'\b(\d{1,2})/(\d{4})\b', t)
    if m_num:
        return (int(m_num.group(2)), min(12, max(1, int(m_num.group(1)))))
    m_y = re.search(r'\b(19\d{2}|20\d{2})\b', t)
    if m_y:
        yr = int(m_y.group(1))
        if re.search(r'\b(pursuing|expected)\b', t, re.I):
            return (yr, 12)
        return (yr, 6)
    return (0, 0)


def _item_sort_key(item: dict) -> tuple[int, int, int, int]:
    if not isinstance(item, dict):
        return (0, 0, 0, 0)
    if item.get('isCurrent'):
        start_ym = _parse_single_date(item.get('startDate') or item.get('dates') or '')
        return (9999, 12, start_ym[0], start_ym[1])
    dates = (item.get('dates') or '').strip()
    start_s = (item.get('startDate') or '').strip()
    end_s = (item.get('endDate') or '').strip()
    if not end_s and dates:
        parts = re.split(r'\s*(?:–|—|-|\bto\b)\s*', dates, maxsplit=1, flags=re.I)
        if len(parts) == 2:
            start_s = start_s or parts[0]
            end_s = parts[1]
        else:
            end_s = parts[0]
    end_ym = _parse_single_date(end_s or dates)
    start_ym = _parse_single_date(start_s or dates)
    if end_ym == (0, 0):
        end_ym = start_ym
    return (end_ym[0], end_ym[1], start_ym[0], start_ym[1])


def _sort_chronological_desc(items: list) -> list:
    if not items or len(items) < 2:
        return items
    keyed = [(idx, _item_sort_key(it), it) for idx, it in enumerate(items)]
    if not any(k[1][0] > 0 for k in keyed):
        return items
    keyed.sort(key=lambda x: (-x[1][0], -x[1][1], -x[1][2], -x[1][3], x[0]))
    return [x[2] for x in keyed]


def sanitize_extracted_resume(data):
    if not isinstance(data, dict):
        return data
        
    work_exp = data.get('workExperience') or []
    cleaned_exp = []
    for item in work_exp:
        if not isinstance(item, dict):
            continue
        company = (item.get('company') or '').strip()
        role = (item.get('role') or '').strip()
        location = (item.get('location') or '').strip()
        start_date = (item.get('startDate') or '').strip()
        end_date = (item.get('endDate') or '').strip()
        dates = (item.get('dates') or '').strip()
        bullets = [str(b).strip() for b in item.get('bullets', []) if str(b).strip()]
        
        # 1. Clean leaked dates from company & role
        for target_str in [company, role]:
            d_match = DATE_CLEANUP_REGEX.search(target_str)
            if d_match:
                if not dates:
                    dates = d_match.group(0).strip()
                company = company.replace(d_match.group(0), '').strip(' -–|:')
                role = role.replace(d_match.group(0), '').strip(' -–|:')
                
        # 2. Check for Role & Company Inversion Heuristics
        role_has_comp_suffix = bool(COMPANY_SUFFIX_REGEX.search(role))
        comp_has_comp_suffix = bool(COMPANY_SUFFIX_REGEX.search(company))
        comp_has_role_keyword = bool(ROLE_TITLE_KEYWORDS.search(company))
        role_has_role_keyword = bool(ROLE_TITLE_KEYWORDS.search(role))
        
        if (role_has_comp_suffix and not comp_has_comp_suffix) or (comp_has_role_keyword and not role_has_role_keyword):
            company, role = role, company
            
        # 3. Clean up formatting
        company = re.sub(r'^[–—\-|\s]+|[–—\-|\s]+$', '', company)
        role = re.sub(r'^[–—\-|\s]+|[–—\-|\s]+$', '', role)
        
        if not dates and (start_date or end_date):
            dates = f"{start_date} – {end_date}".strip(' –')
            
        cleaned_exp.append({
            'company': company or 'Organization',
            'role': role or 'Professional Role',
            'location': location,
            'startDate': start_date,
            'endDate': end_date,
            'dates': _normalize_dates_str(dates),
            'isCurrent': bool(item.get('isCurrent', False) or re.search(r'\b(present|current|ongoing)\b', dates, re.I)),
            'bullets': [_clean_bullet(b) for b in bullets if _clean_bullet(b)]
        })
    data['workExperience'] = _sort_chronological_desc(cleaned_exp)
    
    # Clean up education
    edu_list = data.get('education') or []
    cleaned_edu = []
    for edu in edu_list:
        if not isinstance(edu, dict):
            continue
        inst = (edu.get('institution') or edu.get('school') or '').strip()
        degree = (edu.get('degree') or '').strip()
        loc = (edu.get('location') or '').strip()
        dates = (edu.get('dates') or '').strip()
        if not dates and (edu.get('startDate') or edu.get('endDate')):
            dates = f"{edu.get('startDate', '')} – {edu.get('endDate', '')}".strip(' –')
        details = (edu.get('details') or edu.get('fieldOfStudy') or edu.get('gpaOrHonors') or '').strip()
        cleaned_edu.append({
            'institution': inst or 'Accredited Institution',
            'school': inst or 'Accredited Institution',
            'degree': degree or 'Degree Program',
            'location': loc,
            'dates': _normalize_dates_str(dates),
            'details': details,
            'bullets': [_clean_bullet(b) for b in (edu.get('bullets') or []) if _clean_bullet(b)]
        })
    data['education'] = _sort_chronological_desc(cleaned_edu)

    # Clean up projects (sort chronologically if dated, clean bullets)
    proj_list = data.get('projects') or []
    cleaned_proj = []
    for pr in proj_list:
        if not isinstance(pr, dict):
            continue
        cleaned_proj.append({
            'title': (pr.get('title') or 'Project').strip(),
            'roleOrTech': (pr.get('roleOrTech') or '').strip(),
            'link': (pr.get('link') or '').strip(),
            'dates': _normalize_dates_str(pr.get('dates') or ''),
            'bullets': [_clean_bullet(b) for b in (pr.get('bullets') or []) if _clean_bullet(b)],
        })
    data['projects'] = _sort_chronological_desc(cleaned_proj)

    # Clean up skills
    skills_list = data.get('skills') or []
    cleaned_skills = []
    for s in skills_list:
        if isinstance(s, dict):
            cat = s.get('category', 'Core Competencies')
            items = s.get('items', '')
            if isinstance(items, list):
                items = ', '.join(str(x).strip() for x in items)
            cleaned_skills.append({'category': cat, 'items': items})
    data['skills'] = cleaned_skills

    # Normalize abstract / customSections
    raw_custom = data.get('customSections') or data.get('additional') or []
    cleaned_custom = []
    for idx, sec in enumerate(raw_custom):
        if not isinstance(sec, dict):
            continue
        sec_title = (sec.get('title') or sec.get('name') or '').strip()
        if not sec_title:
            continue
        raw_entries = sec.get('entries') or sec.get('items') or []
        entries = []
        for ent in raw_entries:
            if isinstance(ent, str):
                txt = _clean_bullet(ent)
                if txt:
                    entries.append({'title': txt, 'subtitle': '', 'dates': '', 'link': '', 'bullets': []})
            elif isinstance(ent, dict):
                e_title = (ent.get('title') or ent.get('name') or ent.get('text') or '').strip()
                e_sub = (ent.get('subtitle') or ent.get('issuer') or ent.get('organization') or '').strip()
                e_dates = _normalize_dates_str(ent.get('dates') or '')
                e_link = (ent.get('link') or '').strip()
                e_bullets = [_clean_bullet(b) for b in (ent.get('bullets') or []) if _clean_bullet(b)]
                if not e_bullets and ent.get('description'):
                    d_txt = _clean_bullet(ent.get('description'))
                    if d_txt:
                        e_bullets = [d_txt]
                if e_title or e_sub or e_bullets:
                    entries.append({
                        'title': e_title or e_sub or 'Entry',
                        'subtitle': e_sub if e_title else '',
                        'dates': e_dates,
                        'link': e_link,
                        'bullets': e_bullets,
                    })
        if entries:
            cleaned_custom.append({
                'id': sec.get('id') or f'custom_{idx}_{re.sub(r"[^a-z0-9]+", "_", sec_title.lower()).strip("_")}',
                'title': sec_title,
                'entries': entries,
            })
    data['customSections'] = cleaned_custom

    return data

def deterministic_extract_structured_resume(raw_text: str) -> dict:
    """AI-key-independent deterministic resume parser guaranteeing clean section separation."""
    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"^[ \t]*[•●○■▪▫–—➢✓*+>][ \t]*", "- ", text, flags=re.M)

    # Split inline section headers like "Key Technical Projects - Recon Audit..."
    header_map = [
        ("SUMMARY", r"(?:Professional\s+Summary|Executive\s+Summary|Career\s+Summary|Career\s+Profile|Summary|Profile|Objective)"),
        ("SKILLS", r"(?:Technical\s+Arsenal|Technical\s+Skills|Core\s+Competencies|Key\s+Skills|Skills)"),
        ("EXPERIENCE", r"(?:Professional\s+Experience|Work\s+Experience|Work\s+&\s+Leadership\s+Experience|Work\s+History|Employment\s+History|Experience|Internships)"),
        ("PROJECTS", r"(?:Key\s+Technical\s+Projects|Featured\s+Technical\s+Projects|Technical\s+Projects|Key\s+Projects(?:\s*&\s*Initiatives)?|Academic\s+Projects|Selected\s+Projects|Projects)"),
        ("EDUCATION", r"(?:Educational\s+Qualifications|Academic\s+Background|Education)"),
        ("CERTIFICATIONS", r"(?:Licenses\s*&\s*Certifications|Certifications(?:\s*&\s*Simulations)?|Certificates|Licenses)"),
    ]

    abstract_headers = [
        ("Awards & Honors", r"(?:Awards\s*(?:&|and)\s*Honors|Honors\s*(?:&|and)\s*Awards|Awards|Honors|Recognitions)"),
        ("Appreciation", r"(?:Appreciation|Letters\s+of\s+Appreciation|Commendations)"),
        ("Endorsements", r"(?:Endorsements|Recommendations|Testimonials|References)"),
        ("Achievements", r"(?:Key\s+Achievements|Achievements|Accomplishments)"),
        ("Publications", r"(?:Publications(?:\s*(?:&|and)\s*Research)?|Research\s+Papers)"),
        ("Volunteer Experience", r"(?:Volunteer\s+Experience|Volunteering|Community\s+Service)"),
        ("Patents", r"(?:Patents(?:\s*(?:&|and)\s*Inventions)?)"),
        ("Leadership", r"(?:Leadership(?:\s*(?:&|and)\s*Activities)?|Extracurricular\s+Activities|Co-Curricular\s+Activities)"),
        ("Languages", r"(?:Languages(?:\s*(?:&|and)\s*Proficiencies)?)"),
    ]

    for sec_key, pat in header_map:
        text = re.sub(
            rf"(?:^|\n)[ \t]*(?:#{{1,4}}[ \t]*)?(?:\*\*)?({pat})(?:\*\*)?[ \t]*[:\-–—|][ \t]*(?=[A-Za-z0-9])",
            f"\n\n###SEC:{sec_key}###\n",
            text,
            flags=re.I,
        )
        text = re.sub(
            rf"(?:^|\n)[ \t]*(?:#{{1,4}}[ \t]*)?(?:\*\*)?(?:{pat})(?:\*\*)?[ \t]*[:\-–—|]?[ \t]*(?=\n|$)",
            f"\n\n###SEC:{sec_key}###\n",
            text,
            flags=re.I,
        )

    for abs_title, pat in abstract_headers:
        text = re.sub(
            rf"(?:^|\n)[ \t]*(?:#{{1,4}}[ \t]*)?(?:\*\*)?({pat})(?:\*\*)?[ \t]*[:\-–—|][ \t]*(?=[A-Za-z0-9])",
            f"\n\n###CUSTOM:{abs_title}###\n",
            text,
            flags=re.I,
        )
        text = re.sub(
            rf"(?:^|\n)[ \t]*(?:#{{1,4}}[ \t]*)?(?:\*\*)?(?:{pat})(?:\*\*)?[ \t]*[:\-–—|]?[ \t]*(?=\n|$)",
            f"\n\n###CUSTOM:{abs_title}###\n",
            text,
            flags=re.I,
        )

    parts = re.split(r"###(SEC:[A-Z]+|CUSTOM:[^#]+)###", text)
    header_lines = [ln.strip() for ln in parts[0].splitlines() if ln.strip()]
    full_name = header_lines[0] if header_lines else "Candidate Name"
    email_m = re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", parts[0])
    phone_m = re.search(r"(?:\+?\d{1,3}[-.\s]?)?\(?\d{3,5}\)?[-.\s]?\d{3,5}[-.\s]?\d{3,5}", parts[0])
    li_m = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9_-]+", parts[0], re.I)
    gh_m = re.search(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9_-]+", parts[0], re.I)

    sec_buckets = {"SUMMARY": "", "SKILLS": "", "EXPERIENCE": "", "PROJECTS": "", "EDUCATION": "", "CERTIFICATIONS": ""}
    custom_buckets = {}
    for idx in range(1, len(parts), 2):
        tag = parts[idx]
        v = parts[idx + 1].strip() if idx + 1 < len(parts) else ""
        if not v:
            continue
        if tag.startswith("SEC:"):
            k = tag[4:]
            if k in sec_buckets:
                sec_buckets[k] = (sec_buckets[k] + "\n" + v).strip()
        elif tag.startswith("CUSTOM:"):
            c_title = tag[7:]
            custom_buckets[c_title] = (custom_buckets.get(c_title, "") + "\n" + v).strip()

    date_re = re.compile(r"(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{4})\s*(?:–|-|to|—)\s*(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{4}|Present|Current)", re.I)

    def _rejoin_bullets(raw_sec: str, is_exp: bool):
        lines = [ln.strip() for ln in raw_sec.splitlines() if ln.strip()]
        entries = []
        hdrs, bullets = [], []

        def _is_new_hdr(line: str, prev_b: str) -> bool:
            if is_exp and date_re.search(line):
                return True
            if "|" in line and len(line) <= 100 and not line.endswith((".", ",", ";")):
                return True
            if prev_b and not prev_b.rstrip().endswith((".", "!", "?", ")")):
                return False
            if line[0].islower() or line.endswith((",", ";")):
                return False
            return len(line) <= 110

        def _commit():
            if not hdrs and not bullets:
                return
            h = " | ".join(hdrs)
            d_m = date_re.search(h)
            dates = d_m.group(0) if d_m else ""
            if dates:
                h = h.replace(dates, "").strip(" |-")
            if is_exp:
                segs = [s.strip() for s in h.split("|") if s.strip()]
                entries.append({
                    "company": segs[0] if segs else "Organization",
                    "role": " - ".join(segs[1:]) if len(segs) > 1 else "Role",
                    "location": "",
                    "dates": dates,
                    "bullets": list(bullets),
                })
            else:
                entries.append({
                    "title": h or "Project",
                    "dates": dates,
                    "bullets": list(bullets),
                })
            hdrs.clear()
            bullets.clear()

        for ln in lines:
            if ln.startswith("- "):
                bullets.append(ln[2:].strip())
            elif bullets and not _is_new_hdr(ln, bullets[-1]):
                bullets[-1] = (bullets[-1] + " " + ln).strip()
            else:
                if bullets:
                    _commit()
                hdrs.append(ln)
        _commit()
        return entries

    skills = []
    for ln in sec_buckets["SKILLS"].splitlines():
        ln = ln.lstrip("- ").strip()
        if ":" in ln and ln.index(":") < 40:
            c, it = ln.split(":", 1)
            skills.append({"category": c.strip(), "items": it.strip()})
        elif ln:
            skills.append({"category": "Core Skills", "items": ln})

    education = []
    for ln in sec_buckets["EDUCATION"].splitlines():
        ln = ln.lstrip("- ").strip()
        if ln:
            d_m = date_re.search(ln)
            ed_dates = d_m.group(0) if d_m else ""
            if not ed_dates:
                y_m = re.search(r"\b(19\d{2}|20\d{2})\b", ln)
                if y_m:
                    ed_dates = y_m.group(1)
            inst_clean = ln.replace(ed_dates, "").strip(" |-–—") if ed_dates else ln
            education.append({"institution": inst_clean or ln, "school": inst_clean or ln, "degree": "", "location": "", "dates": ed_dates, "details": "", "bullets": []})

    certs = [ln.lstrip("- ").strip() for ln in sec_buckets["CERTIFICATIONS"].splitlines() if ln.strip()]

    custom_sections = []
    for c_title, c_body in custom_buckets.items():
        entries = []
        for ln in c_body.splitlines():
            clean_ln = ln.lstrip("- ").strip()
            if not clean_ln:
                continue
            d_m = date_re.search(clean_ln) or re.search(r"\b(19\d{2}|20\d{2})\b", clean_ln)
            dt = d_m.group(0) if d_m else ""
            head = clean_ln.replace(dt, "").strip(" |-–—") if dt else clean_ln
            entries.append({"title": head or clean_ln, "subtitle": "", "dates": dt, "link": "", "bullets": []})
        if entries:
            custom_sections.append({"title": c_title, "entries": entries})

    return sanitize_extracted_resume({
        "personalInfo": {
            "fullName": full_name,
            "email": email_m.group(0) if email_m else "",
            "phone": phone_m.group(0) if phone_m else "",
            "linkedinUrl": li_m.group(0) if li_m else "",
            "portfolioUrl": gh_m.group(0) if gh_m else "",
            "summary": re.sub(r"\s+", " ", sec_buckets["SUMMARY"]).strip(),
        },
        "workExperience": _rejoin_bullets(sec_buckets["EXPERIENCE"], True),
        "projects": _rejoin_bullets(sec_buckets["PROJECTS"], False),
        "skills": skills,
        "education": education,
        "certifications": certs,
        "customSections": custom_sections,
    })


async def extract_structured_resume(raw_text, file_name="", server_api_key=None, model=None, return_meta=False):
    api_key = server_api_key or os.environ.get('GEMINI_API_KEY')
    if not api_key:
        det = deterministic_extract_structured_resume(raw_text)
        return (det, False) if return_meta else det

    model = model or os.environ.get('GEMINI_MODEL') or 'gemini-3.5-flash-lite'

    user_prompt = f"Extract the following resume text into canonical JSON format. Attached file name: {file_name or 'N/A'}\n\nResume Text:\n{raw_text}"
    messages = [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt}
    ]

    try:
        raw_response = await call_gemini(
            messages,
            api_key,
            model,
            timeout=60.0,
            max_tokens=4000,
            response_format={"type": "json_object"},
        )
        parsed = extract_json(raw_response)
        if parsed and isinstance(parsed, dict):
            cleaned = sanitize_extracted_resume(parsed)
            return (cleaned, True) if return_meta else cleaned
    except Exception as exc:
        print(f"[Gemini] Structured extraction failed, falling back to deterministic parser: {exc}")

    det = deterministic_extract_structured_resume(raw_text)
    return (det, False) if return_meta else det

def build_prompts(payload):
    mode = payload.get('mode', 'strengths_weaknesses')
    jd = payload.get('jobDescription', '').strip() or 'N/A'
    skills = payload.get('skills', [])
    resume_text = payload.get('resumeText', '')
    structured_resume = payload.get('structuredResume')
    file_name = payload.get('fileName', '')
    file_data_uri = payload.get('fileDataUri', '')
    
    has_jd = jd != 'N/A'
    
    skills_text = ''
    if skills:
        skills_list = skills if isinstance(skills, list) else [str(skills)]
        if any(str(s).strip() for s in skills_list):
            skills_joined = ', '.join(str(s) for s in skills_list) if isinstance(skills, list) else str(skills)
            skills_text = f"Target Skills/Keywords:\n{skills_joined}"
            if has_jd:
                skills_text += '\n(PRIORITY DIRECTIVE: Job Description requirements take primary precedence over individual skills)'
                
    if resume_text and structured_resume and isinstance(structured_resume, dict):
        text_ref = (
            "Complete Candidate Resume Text (SOURCE OF TRUTH — preserve ALL entries):\n"
            + resume_text
            + "\n\nParsed Structured JSON Reference:\n"
            + json.dumps(structured_resume, indent=2)
        )
    elif resume_text:
        text_ref = resume_text
    elif structured_resume and isinstance(structured_resume, dict):
        text_ref = "Candidate Resume Structured JSON:\n" + json.dumps(structured_resume, indent=2)
    elif file_name:
        text_ref = f"Attached file: {file_name}"
    else:
        text_ref = "See attached resume image"
    
    prompt_parts = [
        f"Diagnosis Mode: {mode}",
        MODE_INSTRUCTIONS.get(mode, ''),
        f"Target Job Description:\n{jd}"
    ]
    if skills_text:
        prompt_parts.append(skills_text)
    prompt_parts.append(f"Candidate Resume Content:\n{text_ref}")
    
    user_prompt = '\n\n'.join(p for p in prompt_parts if p)
    
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT}
    ]
    
    # Only send page image when extracted text is empty (e.g., scanned PDF/image upload)
    if file_data_uri and file_data_uri.startswith('data:image/') and not resume_text.strip():
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": file_data_uri}}
            ]
        })
    else:
        messages.append({
            "role": "user",
            "content": user_prompt
        })
        
    return {"systemPrompt": SYSTEM_PROMPT, "userPrompt": user_prompt, "messages": messages}

from tools import web_search
import asyncio

GEMINI_FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
]


def _strip_images_from_messages(messages):
    """Return a text-only copy of messages so text-only fallbacks never fail on image_url parts."""
    cleaned = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list):
            text_parts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
            cleaned.append({"role": msg["role"], "content": "\n".join(text_parts)})
        else:
            cleaned.append(msg)
    return cleaned


def _messages_to_gemini_payload(messages, max_tokens=2500, response_format=None):
    """Convert OpenAI-style messages (including data-URI images) to Google Gemini generateContent payload."""
    system_texts = []
    contents = []

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content")
        if role == "system":
            if isinstance(content, str) and content.strip():
                system_texts.append(content.strip())
            continue

        parts = []
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "text" and item.get("text"):
                    parts.append({"text": str(item["text"])})
                elif item.get("type") == "image_url":
                    url = str((item.get("image_url") or {}).get("url") or "")
                    if url.startswith("data:") and ";base64," in url:
                        header, b64_data = url.split(";base64,", 1)
                        mime = header[5:] or "image/png"
                        parts.append({"inlineData": {"mimeType": mime, "data": b64_data}})
        elif isinstance(content, str) and content.strip():
            parts.append({"text": content})

        if parts:
            gemini_role = "model" if role == "assistant" else "user"
            contents.append({"role": gemini_role, "parts": parts})

    body = {
        "contents": contents,
        "generationConfig": {
            "maxOutputTokens": max_tokens,
        },
    }
    if system_texts:
        body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_texts)}]}
    if response_format and response_format.get("type") == "json_object":
        body["generationConfig"]["responseMimeType"] = "application/json"
    return body


async def call_gemini(messages, api_key, model="gemini-3.5-flash-lite", timeout=60.0, max_tokens=2500, response_format=None):
    chosen = (model or "gemini-3.5-flash-lite").strip()
    if chosen.startswith("models/"):
        chosen = chosen[7:]
    if chosen not in GEMINI_FALLBACK_MODELS and not chosen.startswith("gemini-"):
        chosen = "gemini-3.5-flash-lite"

    candidate_models = [chosen]
    for fb in GEMINI_FALLBACK_MODELS:
        if fb not in candidate_models:
            candidate_models.append(fb)

    active_messages = messages
    async with httpx.AsyncClient(timeout=timeout) as client:
        last_error = None
        for current_model in candidate_models:
            for attempt in range(2):
                payload = _messages_to_gemini_payload(
                    active_messages,
                    max_tokens=max_tokens,
                    response_format=response_format,
                )
                try:
                    response = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{current_model}:generateContent",
                        params={"key": api_key},
                        headers={"Content-Type": "application/json"},
                        json=payload,
                    )

                    if response.status_code == 200:
                        res_json = response.json()
                        candidates = res_json.get("candidates") or []
                        if candidates:
                            parts = (candidates[0].get("content") or {}).get("parts") or []
                            texts = [p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text") and not p.get("thought")]
                            combined = "\n".join(texts).strip()
                            if combined:
                                return combined
                        last_error = f"Empty response from Gemini model {current_model}"
                        break

                    elif response.status_code == 429 or "rate" in response.text.lower() or "quota" in response.text.lower():
                        if attempt == 0:
                            print(f"[Gemini] Model {current_model} rate-limited (429). Backing off 1.5s...")
                            await asyncio.sleep(1.5)
                            continue
                        last_error = f"HTTP 429: {current_model} rate-limited"
                        break

                    elif response.status_code in (400, 404) and "image" in response.text.lower():
                        print(f"[Gemini] {current_model} rejected image input, retrying as text-only...")
                        active_messages = _strip_images_from_messages(active_messages)
                        continue

                    else:
                        try:
                            err_body = response.json()
                            msg = err_body.get("error", {}).get("message")
                        except Exception:
                            msg = response.text
                        last_error = f"HTTP {response.status_code}: {msg}"
                        if response.status_code in [500, 502, 503, 504]:
                            await asyncio.sleep(1.5)
                            continue
                        break
                except httpx.TimeoutException:
                    print(f"[Gemini] Timeout on {current_model}, retrying...")
                    last_error = f"Timeout on {current_model}"
                    await asyncio.sleep(1.5)
                    continue
                except Exception as e:
                    last_error = str(e)
                    await asyncio.sleep(1)

        raise ValueError(last_error or "All candidate Gemini models failed to return a valid response.")


async def diagnose_resume(payload, server_api_key=None):
    api_key = payload.get('apiKey', '').strip() or server_api_key or os.environ.get('GEMINI_API_KEY')
    if not api_key:
        raise ValueError("Gemini API Key is required. Set GEMINI_API_KEY in the backend .env file.")

    model = payload.get('model') or os.environ.get('GEMINI_MODEL') or 'gemini-3.5-flash-lite'
    
    jd = payload.get('jobDescription', '').strip() or 'N/A'
    resume_text = payload.get('resumeText', '')
    
    start_time = time.time()
    
    # ---------------------------------------------------------
    # AGENT 1: RESEARCHER
    # ---------------------------------------------------------
    research_report = "No external research conducted (no job description provided)."
    if jd != 'N/A':
        print(f"\n[Multi-Agent System] Agent 1 (Researcher) activated.")
        search_query = f"trending skills and keywords for {jd[:80].replace(chr(10), ' ')}"
        print(f"[Researcher] Executing web search: '{search_query}'...")
        # Run synchronous web search in a thread to avoid blocking the event loop
        search_results = await asyncio.to_thread(web_search, search_query)
        print(f"[Researcher] Web search completed. Analyzing context...")
        print(f"\n[Researcher] === WEB SEARCH RESULTS ===\n{search_results}\n=======================================\n")
        
        researcher_messages = [
            {"role": "system", "content": "You are an expert Career Researcher. Analyze the job context and web search results to identify the top 10 most critical ATS keywords, trending skills, and industry requirements for this role."},
            {"role": "user", "content": f"Job Context:\n{jd}\n\nWeb Search Results:\n{search_results}\n\nProvide a concise Research Report listing the most important keywords and trends."}
        ]
        try:
            research_report = await call_gemini(researcher_messages, api_key, model)
            print(f"[Researcher] Research report generated successfully. Passing to Agent 2 (Critique).")
            print(f"\n[Researcher] === RESEARCH REPORT ===\n{research_report}\n====================================\n")
        except Exception as e:
            print(f"[Researcher] Error: {e}")
            research_report = "Failed to generate research report."
    else:
        print("\n[Multi-Agent System] No Job Description provided. Bypassing Agent 1 (Researcher).")

    # ---------------------------------------------------------
    # AGENT 2: CRITIQUE & SYSTEM PARSER (Executive Recruiter & Resume Architect prompt)
    # We will pass the research_report to the standard prompt
    # ---------------------------------------------------------
    print(f"[AGENT] [Multi-Agent System] Agent 2 (Resume Architect) evaluating candidate...")
    prompts = build_prompts(payload)
    
    print(f"\n[Resume Architect] === INPUT PROMPT SUMMARY ===")
    print(f"Mode: {payload.get('mode', 'strengths_weaknesses')}")
    print(f"Has JD: {'Yes' if payload.get('jobDescription', '').strip() else 'No'}")
    print("===============================================\n")

    # Append the research report to the user prompt
    last_content = prompts["messages"][-1]["content"]
    if isinstance(last_content, list):
        last_content[0]["text"] += f"\n\n--- External Research Report ---\n{research_report}"
    else:
        prompts["messages"][-1]["content"] += f"\n\n--- External Research Report ---\n{research_report}"
    
    try:
        raw_critique = await call_gemini(
            prompts["messages"],
            api_key,
            model,
            timeout=120.0,
            max_tokens=8000,
            response_format={"type": "json_object"},
        )
        print(f"[SUCCESS] [Resume Architect] Evaluation and rewriting complete. Returning ATS standard payload.")
        print(f"\n[Resume Architect] === RAW CRITIQUE RESPONSE ===\n{raw_critique}\n================================================\n")
    except Exception as e:
        print(f"[ERROR] [Resume Architect] Error: {e}")
        raise ValueError(f"Critique Agent Error: {e}")
        
    latency_ms = int((time.time() - start_time) * 1000)
    
    parsed = extract_json(raw_critique)
    domain_info = detect_resume_domain(payload.get('resumeText', ''), payload.get('jobDescription', ''))
    
    if parsed and isinstance(parsed, dict):
        rewritten_struct = parsed.get('rewrittenStructuredResume')
        if rewritten_struct and isinstance(rewritten_struct, dict):
            rewritten_struct = sanitize_extracted_resume(rewritten_struct)

        plain_text_ats = structured_to_plain_text(rewritten_struct) or parsed.get('rewrittenResume', '') or raw_critique

        result = {
            'status': 'success',
            'score': clamp_score(parsed.get('score')),
            'summary': parsed.get('summary', '').strip() if isinstance(parsed.get('summary'), str) else '',
            'strengths': to_string_array(parsed.get('strengths')),
            'gaps': to_string_array(parsed.get('gaps')),
            'keywordAnalysis': parsed.get('keywordAnalysis') if isinstance(parsed.get('keywordAnalysis'), dict) else None,
            'mismatchedItems': parsed.get('mismatchedItems') if isinstance(parsed.get('mismatchedItems'), list) else [],
            'rewrittenStructuredResume': rewritten_struct,
            'rewrittenResume': plain_text_ats,
            'domain': domain_info['domain'],
            'domainLabel': domain_info['label'],
            'latencyMs': latency_ms,
            'engine': 'multi_agent_direct'
        }
    else:
        det_struct = (
            payload.get('structuredResume')
            if isinstance(payload.get('structuredResume'), dict)
            else deterministic_extract_structured_resume(payload.get('resumeText', ''))
        )
        fallback_plain = (
            structured_to_plain_text(det_struct)
            or payload.get('resumeText', '')
            or ('' if raw_critique.lstrip().startswith('{') else raw_critique)
        )
        result = {
            'status': 'success',
            'score': 85,
            'summary': 'Candidate analysis completed.',
            'strengths': [],
            'gaps': [],
            'rewrittenStructuredResume': det_struct,
            'rewrittenResume': fallback_plain,
            'domain': domain_info['domain'],
            'domainLabel': domain_info['label'],
            'latencyMs': latency_ms,
            'engine': 'multi_agent_direct',
            'parseWarning': True
        }
        
    return sanitize_non_technical_analysis(result, domain_info, payload.get('skills'), payload.get('jobDescription'))
