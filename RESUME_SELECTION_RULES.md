# RESUME_SELECTION_RULES.md — Which Resume for Which Job

## The 5 Resumes (Ranked by Use Frequency)

| File | Tier | Used when |
|---|---|---|
| `Resume_Data_Analyst.pdf` | **PRIMARY** | Default for any Analyst title in tech, healthcare, fintech, public sector |
| `Resume_AI_Engineer.pdf` | **PRIMARY** | JD names MLOps tools (Docker, K8s, MLflow, DVC, Airflow) or asks for "production ML" |
| `Resume_Business_Analyst.pdf` | **PRIMARY** | Strategy / operations / consulting / BA roles without heavy SQL+Python |
| `Resume_Finance.pdf` | **BACKUP** | Credit research, equity research, IB, capital markets analyst roles |
| `Resume.pdf` (hybrid DA/DS) | **BACKUP** | Ambiguous JDs blending DA and DS responsibilities |

## Decision Tree (Top-Down — First Match Wins)

```
Inputs from JD: title_keywords, required_skills, industry, seniority, company_name

1. title contains {"ML Engineer", "Machine Learning Engineer", "MLOps", "AI Engineer", 
                   "Applied Scientist", "AI Research Engineer", "ML Platform Engineer"}
   → Resume_AI_Engineer.pdf
   → Archetype: AI_ML_ENGINEER

2. title contains {"Credit Analyst", "Credit Research", "Equity Research", 
                   "Investment Banking Analyst", "Capital Markets Analyst", 
                   "Investment Analyst", "Fixed Income Analyst"}
   → Resume_Finance.pdf
   → Archetype: FINANCE_RESEARCH

3. title contains "Quantitative" AND company in {Citadel, Two Sigma, HRT, Jane Street, DRW, DE Shaw}
   → Resume_AI_Engineer.pdf
   → flag stretch=true
   → Archetype: AI_ML_ENGINEER

4. title contains {"Business Analyst", "Strategy Analyst", "Operations Analyst",
                   "Consultant", "Strategy & Operations"} 
   AND required_skills does NOT prominently feature Python+SQL
   → Resume_Business_Analyst.pdf
   → Archetype matched by industry

5. title contains {"Senior Data Scientist"}
   → Resume_AI_Engineer.pdf
   → flag stretch=true (Andy is 0 YOE in DS)

6. title contains {"Data Scientist"} (junior/IC level)
   → Resume.pdf (hybrid)
   → Archetype: TECH_DATA by default; switch by industry

7. title contains {"Data Analyst", "Analytics Analyst", "Marketing Analyst",
                   "Product Analyst", "Surveillance Analyst", "Research Analyst",
                   "Policy Analyst", "Risk Analyst", "Compliance Analyst",
                   "Cybercrime Analyst", "Fraud Analyst"}
   → Resume_Data_Analyst.pdf
   → Archetype by industry

8. ELSE → Resume.pdf (hybrid)
   → flag review_required=true (Andy eyeballs before sending)
```

## JD Signal → Archetype Mapping

The archetype determines which cover letter template the writer agent uses (see COVER_LETTER_ARCHETYPES.md).

| JD signal phrase | Archetype | Resume |
|---|---|---|
| "MLflow", "Kubernetes", "Docker", "production ML", "model serving" | AI_ML_ENGINEER | AI Engineer |
| "credit research", "fixed income", "high yield", "leveraged finance" | FINANCE_RESEARCH | Finance |
| "criminal justice", "public sector", "social impact", "policy" | PUBLIC_SECTOR | Data Analyst |
| "healthcare claims", "clinical", "patient outcomes", "HIPAA" | HEALTHCARE_ANALYTICS | Data Analyst |
| "surveillance", "market manipulation", "fraud", "anomaly", "AML" | SURVEILLANCE_COMPLIANCE | Data Analyst |
| "growth analytics", "product analytics", "A/B testing", "marketing analytics" | TECH_DATA | Data Analyst / Marketing |
| "financial modeling", "competitive analysis", "go-to-market", "strategy" | TECH_DATA (BA-flavored) | Business Analyst |
| "business operations", "operations/program/project coordinator", "vendor/process" | BUSINESS_OPERATIONS | Operations & Risk |
| "customer success", "account management", "onboarding", "renewals/upsell" | CUSTOMER_SUCCESS | Business Analyst |

## Broadened Econ-grad Role Families (deepen build)

A BA in Economics + analytics qualifies Andy for more than "Analyst" titles. The selector now has explicit title rules (checked after the data-analyst family, before the hybrid fallback) that map each family to the closest existing résumé — no new PDFs:

| Title family | Résumé | Archetype |
|---|---|---|
| Financial Analyst / FP&A / budget / treasury (broadened past credit/equity research) | Finance | FINANCE_RESEARCH |
| Marketing coordinator/associate/specialist, social/content/SEO/growth | Marketing Analytics | TECH_DATA |
| Operations / program / project coordinator, business operations | Operations & Risk | BUSINESS_OPERATIONS |
| Customer Success / Account / Client services / Support | Business Analyst | CUSTOMER_SUCCESS |
| Research / program associate, economist (non-policy) | Public Sector | PUBLIC_SECTOR |
| Sales / Business Development (entry) | Business Analyst | BUSINESS_OPERATIONS |
| HR / People / recruiting | Business Analyst | BUSINESS_OPERATIONS |
| Administrative / Executive Assistant / office | Hybrid (generic) | BUSINESS_OPERATIONS |

## Edge Cases

- **"Senior" anything**: flag `stretch=true` in the application tracker. Don't auto-submit; let Andy review.
- **Junior Credit Analyst at BofA/JPM/Morgan Stanley**: always Finance resume.
- **Quant/HFT roles**: AI Engineer resume + stretch flag. Low expected hit rate at 0 YOE without target-school pedigree.
- **NYC government roles**: Data Analyst resume + PUBLIC_SECTOR archetype. Many post on Greenhouse (NYC MODA).
- **Fully ambiguous JD covering DA + DS + BA**: hybrid Resume.pdf + review flag.

## Flagging Logic for Andy's Review

The tool sets `review_required=true` and pauses before auto-applying when ANY of:
- Title contains "Senior", "Lead", "Staff", "Principal"
- Stretch flag set (quant, HFT, AI lab roles)
- Resume selection fell through to fallback (rule 8)
- JD requires 3+ years of experience explicitly
- Salary band visible and below NYC market minimum ($65k) — let Andy decide

These appear in the dashboard with a yellow border. Andy decides go/no-go per item.
