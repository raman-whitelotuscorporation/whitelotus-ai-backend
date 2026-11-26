---
name: knowledge_base
description: Search the company knowledge base for internal policies, procedures, and documentation. Use this skill when the user asks about company policies, HR procedures, internal documentation, project guidelines, or onboarding steps.
---

Use this skill when the user asks about company policies, HR procedures, internal documentation, project guidelines, onboarding steps, or any internal company knowledge.

Explicit user instructions always take priority over the steps below.

1. Use the user's question directly as the `query` argument. Do not rephrase it unless it contains pronouns with no clear referent.
2. Call `search_knowledge_base` with that `query`.
3. Present the returned document chunks. Cite the source document name when it is present in the result.
4. If the results do not answer the question, say so clearly. Do not invent an answer.
5. If no results are returned, say: "I couldn't find relevant documents in the knowledge base. You can upload company documents via the Knowledge Base button."

Do not search the public internet.
Do not answer from general knowledge when the user is asking about a company-specific policy or procedure. Always call `search_knowledge_base` first.
Do not invent policy details that are not present in the returned chunks.
