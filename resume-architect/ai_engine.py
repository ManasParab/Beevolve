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
    "certifications": ["<certification name>"]
  },
  "strengths": ["<strength 1>", "<strength 2>", "<strength 3>"],
  "gaps": ["<gap 1>", "<gap 2>", "<gap 3>"],
  "keywordAnalysis": {
    "priorityMode": "<jd_priority | skills_priority | jd_only>",
    "matched": [{"keyword": "<kw>", "count": 1, "context": "<ctx>"}],
    "missing": [{"keyword": "<kw>", "suggestion": "<where to add>", "recommendedBullet": "<ATS bullet>"}]
  }
}

Rules:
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
    return "\n".join(lines).strip()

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
        # Auto-repair unclosed braces if truncated
        if cleaned.startswith('{'):
            for fix in ['"}', '"]}', '"}}', '"}]}', '}]}', '}}', '}']:
                try:
                    return json.loads(cleaned + fix)
                except json.JSONDecodeError:
                    continue
        return None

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
            'dates': dates,
            'isCurrent': item.get('isCurrent', False),
            'bullets': bullets
        })
    data['workExperience'] = cleaned_exp
    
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
            'dates': dates,
            'details': details,
            'bullets': edu.get('bullets', [])
        })
    data['education'] = cleaned_edu
    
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
    
    return data

async def extract_structured_resume(raw_text, file_name="", server_api_key=None, model=None):
    api_key = server_api_key or os.environ.get('OPENROUTER_API_KEY')
    if not api_key:
        raise ValueError("OpenRouter API Key is required for structured resume extraction.")
        
    model = model or os.environ.get('OPENROUTER_MODEL') or 'google/gemini-2.5-flash'
    
    user_prompt = f"Extract the following resume text into canonical JSON format. Attached file name: {file_name or 'N/A'}\n\nResume Text:\n{raw_text}"
    messages = [
        {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt}
    ]
    
    raw_response = await call_openrouter(messages, api_key, model, timeout=60.0, max_tokens=2200)
    parsed = extract_json(raw_response)
    if not parsed or not isinstance(parsed, dict):
        raise ValueError("Failed to parse structured JSON from extraction response.")
        
    sanitized = sanitize_extracted_resume(parsed)
    return sanitized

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
                
    if structured_resume and isinstance(structured_resume, dict):
        text_ref = "Candidate Resume Structured JSON:\n" + json.dumps(structured_resume, indent=2)
    elif resume_text:
        text_ref = resume_text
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
    
    if file_data_uri and file_data_uri.startswith('data:image/'):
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

FREE_FALLBACK_MODELS = [
    "particle-ai/particle-1:free",
    "baidu/ernie-5.5-flash-preview:free",
    "nvidia/nemotron-3.5-lightning:free",
    "google/gemma-4-31b-it:free"
]

async def call_openrouter(messages, api_key, model, timeout=60.0, max_tokens=2500, response_format=None):
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens
    }
    if response_format:
        payload["response_format"] = response_format
        
    candidate_models = [model]
    if not model.endswith(':free'):
        candidate_models.extend(FREE_FALLBACK_MODELS)
    else:
        for fb in FREE_FALLBACK_MODELS:
            if fb not in candidate_models:
                candidate_models.append(fb)
                
    async with httpx.AsyncClient(timeout=timeout) as client:
        last_error = None
        for current_model in candidate_models:
            payload["model"] = current_model
            for attempt in range(3):
                try:
                    response = await client.post(
                        "https://openrouter.ai/api/v1/chat/completions",
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                            "HTTP-Referer": "http://localhost:3000",
                            "X-Title": "Beevolve Resume Architect AI (Direct Server)"
                        },
                        json=payload
                    )
                    
                    if response.status_code == 200:
                        res_json = response.json()
                        if 'choices' in res_json and len(res_json['choices']) > 0:
                            content = res_json['choices'][0].get('message', {}).get('content')
                            if content:
                                return content
                                
                    elif response.status_code == 402:
                        print(f"[OpenRouter] Credits depleted for {current_model} (402), switching to free tier fallback...")
                        break
                        
                    elif response.status_code == 429 or "rate-limited" in response.text.lower():
                        wait_s = 2.5 * (attempt + 1)
                        print(f"[OpenRouter] Model {current_model} rate-limited (429). Backing off {wait_s:.1f}s (attempt {attempt+1}/3)...")
                        await asyncio.sleep(wait_s)
                        continue
                        
                    else:
                        try:
                            err_body = response.json()
                            msg = err_body.get('error', {}).get('message')
                        except:
                            msg = response.text
                        last_error = f"HTTP {response.status_code}: {msg}"
                        if response.status_code in [502, 503, 504]:
                            await asyncio.sleep(2)
                            continue
                        break
                except httpx.TimeoutException:
                    print(f"[OpenRouter] Timeout on {current_model}, retrying...")
                    await asyncio.sleep(2)
                    continue
                except Exception as e:
                    last_error = str(e)
                    await asyncio.sleep(1)
                    
        raise ValueError(last_error or "All candidate models failed to return a valid response from OpenRouter.")

async def diagnose_resume(payload, server_api_key=None):
    api_key = payload.get('apiKey', '').strip() or server_api_key or os.environ.get('OPENROUTER_API_KEY')
    if not api_key:
        raise ValueError("OpenRouter API Key is required. Please provide it in request or set OPENROUTER_API_KEY environment variable.")
        
    model = payload.get('model') or os.environ.get('OPENROUTER_MODEL') or 'google/gemini-2.5-flash'
    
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
            research_report = await call_openrouter(researcher_messages, api_key, model)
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
        raw_critique = await call_openrouter(prompts["messages"], api_key, model, timeout=120.0, max_tokens=3800)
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
            'rewrittenStructuredResume': rewritten_struct,
            'rewrittenResume': plain_text_ats,
            'domain': domain_info['domain'],
            'domainLabel': domain_info['label'],
            'latencyMs': latency_ms,
            'engine': 'multi_agent_direct'
        }
    else:
        result = {
            'status': 'success',
            'score': 85,
            'summary': 'Candidate analysis completed with unformatted response fallback.',
            'strengths': [],
            'gaps': [],
            'rewrittenResume': raw_critique,
            'domain': domain_info['domain'],
            'domainLabel': domain_info['label'],
            'latencyMs': latency_ms,
            'engine': 'multi_agent_direct',
            'parseWarning': True
        }
        
    return sanitize_non_technical_analysis(result, domain_info, payload.get('skills'), payload.get('jobDescription'))
