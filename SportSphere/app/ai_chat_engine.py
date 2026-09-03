import os
import json
import uuid
import re
import urllib.request
import urllib.error
from typing import Optional, List, Dict, Any, Tuple
from app.database import db_session


class AthletIQContextBuilder:
    """
    Builds rich, structured AthletIQ context for Student and Coach personas
    grounded strictly in actual database records.
    """

    @staticmethod
    def build_student_context(student_id: int, sport_id: Optional[int] = None) -> Dict[str, Any]:
        with db_session() as conn:
            cursor = conn.cursor()

            # 1. Student Profile
            cursor.execute("""
                SELECT user_id, name, email, date_of_birth, preferred_sport, bio, created_at
                FROM users WHERE user_id = ? AND role = 'STUDENT'
            """, (student_id,))
            student_row = cursor.fetchone()
            if not student_row:
                raise ValueError(f"Student with ID {student_id} not found")
            profile = dict(student_row)

            # 2. Student Enrolled Sports
            cursor.execute("""
                SELECT ss.id, ss.sport_id, s.name as sport_name, s.category, ss.skill_level, 
                       ss.experience_years, ss.training_goal, ss.start_date
                FROM student_sports ss
                JOIN sports s ON ss.sport_id = s.sport_id
                WHERE ss.student_id = ?
                ORDER BY s.name ASC
            """, (student_id,))
            enrolled_sports = [dict(r) for r in cursor.fetchall()]

            # 3. Practice Sessions with Metrics and Problems
            session_sql = """
                SELECT ps.session_id, ps.sport_id, s.name as sport_name, s.category,
                       ps.date, ps.duration_minutes, ps.intensity, ps.training_type, 
                       ps.training_area, ps.coach_rating, ps.notes, ps.created_at
                FROM practice_sessions ps
                JOIN sports s ON ps.sport_id = s.sport_id
                WHERE ps.student_id = ?
            """
            params = [student_id]
            if sport_id:
                session_sql += " AND ps.sport_id = ?"
                params.append(sport_id)
            session_sql += " ORDER BY ps.date ASC, ps.session_id ASC"

            cursor.execute(session_sql, params)
            sessions = [dict(r) for r in cursor.fetchall()]

            session_ids = [s["session_id"] for s in sessions]
            metrics_by_session: Dict[int, List[Dict[str, Any]]] = {}
            problems_by_session: Dict[int, List[Dict[str, Any]]] = {}

            if session_ids:
                placeholders = ",".join("?" * len(session_ids))
                cursor.execute(f"""
                    SELECT record_id, session_id, metric_name, metric_value, metric_unit
                    FROM performance_records
                    WHERE session_id IN ({placeholders})
                """, session_ids)
                for r in cursor.fetchall():
                    m = dict(r)
                    metrics_by_session.setdefault(m["session_id"], []).append(m)

                cursor.execute(f"""
                    SELECT problem_id, session_id, description, severity, category
                    FROM problems
                    WHERE session_id IN ({placeholders})
                """, session_ids)
                for r in cursor.fetchall():
                    p = dict(r)
                    problems_by_session.setdefault(p["session_id"], []).append(p)

            for s in sessions:
                s["metrics"] = metrics_by_session.get(s["session_id"], [])
                s["problems"] = problems_by_session.get(s["session_id"], [])

            # 4. Aggregate Analytics
            total_sessions = len(sessions)
            total_duration_minutes = sum(s["duration_minutes"] for s in sessions)
            total_hours = round(total_duration_minutes / 60.0, 1)

            ratings = [s["coach_rating"] for s in sessions if s.get("coach_rating") is not None]
            avg_rating = round(sum(ratings) / len(ratings), 1) if ratings else None

            # Calculate Rating Progression / Trend
            rating_trajectory = 0.0
            if len(ratings) >= 2:
                mid = len(ratings) // 2
                first_half = ratings[:mid]
                second_half = ratings[mid:]
                avg_first = sum(first_half) / len(first_half)
                avg_second = sum(second_half) / len(second_half)
                if avg_first > 0:
                    rating_trajectory = round(((avg_second - avg_first) / avg_first) * 100, 1)

            # Metric aggregates across sessions
            metrics_summary: Dict[str, Dict[str, Any]] = {}
            for s in sessions:
                for m in s["metrics"]:
                    m_name = m["metric_name"].strip()
                    if m_name not in metrics_summary:
                        metrics_summary[m_name] = {
                            "unit": m["metric_unit"],
                            "values": [],
                            "sessions": []
                        }
                    metrics_summary[m_name]["values"].append(m["metric_value"])
                    metrics_summary[m_name]["sessions"].append(s["date"])

            for m_name, data in metrics_summary.items():
                vals = data["values"]
                data["count"] = len(vals)
                data["avg"] = round(sum(vals) / len(vals), 2)
                data["min"] = min(vals)
                data["max"] = max(vals)
                data["latest"] = vals[-1]
                if len(vals) >= 2:
                    data["trend_delta"] = round(vals[-1] - vals[0], 2)
                    mid_idx = len(vals) // 2
                    avg_early = sum(vals[:mid_idx]) / mid_idx if mid_idx > 0 else vals[0]
                    avg_late = sum(vals[mid_idx:]) / (len(vals) - mid_idx)
                    data["pct_change"] = round(((avg_late - avg_early) / abs(avg_early) * 100), 1) if avg_early != 0 else 0.0
                else:
                    data["trend_delta"] = 0.0
                    data["pct_change"] = 0.0

            # Struggle / Problem frequency analysis
            problem_frequency: Dict[str, int] = {}
            for s in sessions:
                for p in s["problems"]:
                    p_desc = p["description"].strip()
                    problem_frequency[p_desc] = problem_frequency.get(p_desc, 0) + 1

            recurring_problems = sorted(problem_frequency.items(), key=lambda x: x[1], reverse=True)

            # 5. Goals
            goal_sql = """
                SELECT g.goal_id, g.sport_id, s.name as sport_name, g.title, g.description, 
                       g.metric_name, g.initial_value, g.current_value, g.target_value, 
                       g.unit, g.deadline, g.status, g.created_at
                FROM goals g
                JOIN sports s ON g.sport_id = s.sport_id
                WHERE g.student_id = ?
            """
            g_params = [student_id]
            if sport_id:
                goal_sql += " AND g.sport_id = ?"
                g_params.append(sport_id)
            goal_sql += " ORDER BY g.status ASC, g.deadline ASC"
            cursor.execute(goal_sql, g_params)
            goals = [dict(r) for r in cursor.fetchall()]

            # 6. AI Recommendations
            rec_sql = """
                SELECT ar.recommendation_id, ar.sport_id, s.name as sport_name, ar.session_id, 
                       ar.title, ar.detected_issue, ar.evidence, ar.recommendation_text, 
                       ar.suggested_goal, ar.priority, ar.coach_suggestion, ar.coach_suggested_at,
                       u.name as coach_name, ar.created_at
                FROM ai_recommendations ar
                JOIN sports s ON ar.sport_id = s.sport_id
                LEFT JOIN users u ON ar.coach_id = u.user_id
                WHERE ar.student_id = ?
            """
            r_params = [student_id]
            if sport_id:
                rec_sql += " AND ar.sport_id = ?"
                r_params.append(sport_id)
            rec_sql += " ORDER BY ar.created_at DESC"
            cursor.execute(rec_sql, r_params)
            recommendations = [dict(r) for r in cursor.fetchall()]

            # 7. AI Analyses
            analysis_sql = """
                SELECT aa.analysis_id, aa.sport_id, s.name as sport_name, aa.analysis_text, 
                       aa.detected_issue, aa.trend_type, aa.supporting_evidence, aa.created_at
                FROM ai_analyses aa
                JOIN sports s ON aa.sport_id = s.sport_id
                WHERE aa.student_id = ?
            """
            a_params = [student_id]
            if sport_id:
                analysis_sql += " AND aa.sport_id = ?"
                a_params.append(sport_id)
            analysis_sql += " ORDER BY aa.created_at DESC"
            cursor.execute(analysis_sql, a_params)
            analyses = [dict(r) for r in cursor.fetchall()]

            # 8. Coach Feedback
            fb_sql = """
                SELECT cf.feedback_id, cf.coach_id, u.name as coach_name, u.coaching_specialization,
                       cf.sport_id, s.name as sport_name, cf.session_id, cf.observed_strength, 
                       cf.observed_weakness, cf.feedback_text, cf.recommended_drill, 
                       cf.practice_duration_minutes, cf.priority, cf.student_reply, 
                       cf.student_reply_at, cf.created_at
                FROM coach_feedback cf
                JOIN users u ON cf.coach_id = u.user_id
                JOIN sports s ON cf.sport_id = s.sport_id
                WHERE cf.student_id = ?
            """
            f_params = [student_id]
            if sport_id:
                fb_sql += " AND cf.sport_id = ?"
                f_params.append(sport_id)
            fb_sql += " ORDER BY cf.created_at DESC"
            cursor.execute(fb_sql, f_params)
            coach_feedbacks = [dict(r) for r in cursor.fetchall()]

            # 9. Connected Coaches
            cursor.execute("""
                SELECT cc.connection_id, cc.coach_id, u.name as coach_name, 
                       u.coaching_specialization, u.experience_years, u.certification, cc.status
                FROM coach_connections cc
                JOIN users u ON cc.coach_id = u.user_id
                WHERE cc.student_id = ? AND cc.status = 'ACCEPTED'
            """, (student_id,))
            connected_coaches = [dict(r) for r in cursor.fetchall()]

            # 10. Per-Sport Isolated Breakdown (Prevent Cross-Sport Collapsing)
            sessions_by_sport: Dict[str, List[Dict[str, Any]]] = {}
            for s in sessions:
                sp_name = s["sport_name"]
                sessions_by_sport.setdefault(sp_name, []).append(s)

            sports_breakdown: Dict[str, Dict[str, Any]] = {}
            for sp_name, sp_sessions in sessions_by_sport.items():
                sp_duration = sum(s["duration_minutes"] for s in sp_sessions)
                sp_ratings = [s["coach_rating"] for s in sp_sessions if s.get("coach_rating") is not None]
                sp_probs: Dict[str, int] = {}
                for s in sp_sessions:
                    for p in s.get("problems", []):
                        p_desc = p["description"].strip()
                        sp_probs[p_desc] = sp_probs.get(p_desc, 0) + 1
                sorted_probs = sorted(sp_probs.items(), key=lambda x: x[1], reverse=True)
                sports_breakdown[sp_name] = {
                    "sport_id": sp_sessions[0]["sport_id"],
                    "session_count": len(sp_sessions),
                    "total_hours": round(sp_duration / 60.0, 1),
                    "average_rating": round(sum(sp_ratings) / len(sp_ratings), 1) if sp_ratings else None,
                    "last_practice_date": sp_sessions[-1]["date"],
                    "recurring_problems": sorted_probs,
                    "top_problem": sorted_probs[0][0] if sorted_probs else "None recorded"
                }

        return {
            "role": "STUDENT",
            "profile": profile,
            "enrolled_sports": enrolled_sports,
            "sessions": sessions,
            "sessions_by_sport": sessions_by_sport,
            "sports_breakdown": sports_breakdown,
            "session_count": total_sessions,
            "total_practice_hours": total_hours,
            "average_rating": avg_rating,
            "rating_trajectory_pct": rating_trajectory,
            "metrics_summary": metrics_summary,
            "recurring_problems": recurring_problems,
            "goals": goals,
            "ai_recommendations": recommendations,
            "ai_analyses": analyses,
            "coach_feedbacks": coach_feedbacks,
            "connected_coaches": connected_coaches
        }

    @staticmethod
    def build_coach_context(coach_id: int, target_student_id: Optional[int] = None, sport_id: Optional[int] = None) -> Dict[str, Any]:
        with db_session() as conn:
            cursor = conn.cursor()

            # 1. Coach Profile
            cursor.execute("""
                SELECT user_id, name, email, coaching_specialization, experience_years, 
                       certification, bio, created_at
                FROM users WHERE user_id = ? AND role = 'COACH'
            """, (coach_id,))
            coach_row = cursor.fetchone()
            if not coach_row:
                raise ValueError(f"Coach with ID {coach_id} not found")
            coach_profile = dict(coach_row)

            # 2. Get Authorized Connected Students (STRICT SECURITY CHECK)
            cursor.execute("""
                SELECT cc.student_id, u.name, u.email, u.preferred_sport, u.date_of_birth, cc.created_at as connected_at
                FROM coach_connections cc
                JOIN users u ON cc.student_id = u.user_id
                WHERE cc.coach_id = ? AND cc.status = 'ACCEPTED'
                ORDER BY u.name ASC
            """, (coach_id,))
            connected_students = [dict(r) for r in cursor.fetchall()]
            authorized_student_ids = {s["student_id"] for s in connected_students}

            # Enforce authorization if target_student_id requested
            if target_student_id is not None:
                if target_student_id not in authorized_student_ids:
                    raise PermissionError(f"Access Denied: Coach is not connected to student ID {target_student_id}")

            # Check coach specialization
            coach_spec = coach_profile.get("coaching_specialization")
            coach_sport_id = None
            coach_sport_name = None
            if coach_spec:
                cursor.execute("SELECT sport_id, name FROM sports WHERE LOWER(name) LIKE ? OR LOWER(?) LIKE '%' || LOWER(name) || '%'", (f"%{coach_spec.lower()}%", coach_spec.lower()))
                sp_row = cursor.fetchone()
                if sp_row:
                    coach_sport_id = sp_row["sport_id"]
                    coach_sport_name = sp_row["name"]
                else:
                    coach_sport_name = coach_spec.capitalize()

            # 3. Aggregate stats for all authorized students
            students_summary = []
            for st in connected_students:
                s_id = st["student_id"]
                if coach_sport_id:
                    # Practice session count and avg rating strictly for coach's sport
                    cursor.execute("""
                        SELECT COUNT(session_id) as session_count, 
                               SUM(duration_minutes) as total_mins,
                               AVG(coach_rating) as avg_rating,
                               MAX(date) as last_practice_date
                        FROM practice_sessions
                        WHERE student_id = ? AND sport_id = ?
                    """, (s_id, coach_sport_id))
                    stats_row = dict(cursor.fetchone() or {})

                    # Count problems strictly for coach's sport
                    cursor.execute("""
                        SELECT COUNT(p.problem_id) as problem_count
                        FROM problems p
                        JOIN practice_sessions ps ON p.session_id = ps.session_id
                        WHERE ps.student_id = ? AND ps.sport_id = ?
                    """, (s_id, coach_sport_id))
                    prob_count = cursor.fetchone()["problem_count"]

                    # Recent unaddressed AI recommendations strictly for coach's sport
                    cursor.execute("""
                        SELECT COUNT(recommendation_id) as rec_count
                        FROM ai_recommendations
                        WHERE student_id = ? AND sport_id = ? AND (coach_suggestion IS NULL OR coach_suggestion = '')
                    """, (s_id, coach_sport_id))
                    unanswered_recs = cursor.fetchone()["rec_count"]

                    st_sports = [{"sport_name": coach_sport_name, "count": stats_row.get("session_count") or 0, "mins": stats_row.get("total_mins") or 0}]
                    sports_list = [coach_sport_name]
                    preferred_sport = coach_sport_name
                else:
                    # Generic coach: practice sessions across all sports
                    cursor.execute("""
                        SELECT COUNT(session_id) as session_count, 
                               SUM(duration_minutes) as total_mins,
                               AVG(coach_rating) as avg_rating,
                               MAX(date) as last_practice_date
                        FROM practice_sessions
                        WHERE student_id = ?
                    """, (s_id,))
                    stats_row = dict(cursor.fetchone() or {})

                    cursor.execute("""
                        SELECT COUNT(p.problem_id) as problem_count
                        FROM problems p
                        JOIN practice_sessions ps ON p.session_id = ps.session_id
                        WHERE ps.student_id = ?
                    """, (s_id,))
                    prob_count = cursor.fetchone()["problem_count"]

                    cursor.execute("""
                        SELECT COUNT(recommendation_id) as rec_count
                        FROM ai_recommendations
                        WHERE student_id = ? AND (coach_suggestion IS NULL OR coach_suggestion = '')
                    """, (s_id,))
                    unanswered_recs = cursor.fetchone()["rec_count"]

                    cursor.execute("""
                        SELECT s.name as sport_name, COUNT(ps.session_id) as count, 
                               SUM(ps.duration_minutes) as mins, AVG(ps.coach_rating) as avg_r,
                               MAX(ps.date) as last_date
                        FROM practice_sessions ps
                        JOIN sports s ON ps.sport_id = s.sport_id
                        WHERE ps.student_id = ?
                        GROUP BY s.name
                        ORDER BY count DESC
                    """, (s_id,))
                    st_sports = [dict(r) for r in cursor.fetchall()]
                    sports_list = [sp["sport_name"] for sp in st_sports]
                    preferred_sport = ", ".join(sports_list) if sports_list else (st["preferred_sport"] or "Sports")

                st_summary = {
                    "student_id": s_id,
                    "name": st["name"],
                    "email": st["email"],
                    "preferred_sport": preferred_sport,
                    "sports_list": sports_list,
                    "sports_breakdown": st_sports,
                    "session_count": stats_row.get("session_count") or 0,
                    "total_practice_hours": round((stats_row.get("total_mins") or 0) / 60.0, 1),
                    "average_rating": round(stats_row.get("avg_rating"), 1) if stats_row.get("avg_rating") else None,
                    "last_practice_date": stats_row.get("last_practice_date"),
                    "total_problems_logged": prob_count or 0,
                    "unaddressed_ai_recs": unanswered_recs or 0,
                    "needs_attention": (prob_count > 2) or (stats_row.get("avg_rating") and stats_row.get("avg_rating") < 6.5) or (unanswered_recs > 0)
                }
                students_summary.append(st_summary)

            # If specific target student is requested, load their full student context scoped to coach's sport
            target_student_details = None
            if target_student_id is not None:
                effective_sport_id = sport_id or coach_sport_id
                target_student_details = AthletIQContextBuilder.build_student_context(target_student_id, effective_sport_id)

            team_problems = []
            recent_activity = []
            if authorized_student_ids:
                placeholders = ",".join("?" * len(authorized_student_ids))
                if coach_sport_id:
                    cursor.execute(f"""
                        SELECT p.description, COUNT(p.problem_id) as freq, COUNT(DISTINCT ps.student_id) as athlete_count
                        FROM problems p
                        JOIN practice_sessions ps ON p.session_id = ps.session_id
                        WHERE ps.student_id IN ({placeholders}) AND ps.sport_id = ?
                        GROUP BY p.description
                        ORDER BY freq DESC
                        LIMIT 10
                    """, list(authorized_student_ids) + [coach_sport_id])
                    team_problems = [dict(r) for r in cursor.fetchall()]

                    cursor.execute(f"""
                        SELECT ps.session_id, ps.student_id, u.name as student_name,
                               ps.sport_id, s.name as sport_name, ps.date, ps.duration_minutes,
                               ps.intensity, ps.training_type, ps.training_area, ps.coach_rating, ps.notes
                        FROM practice_sessions ps
                        JOIN users u ON ps.student_id = u.user_id
                        JOIN sports s ON ps.sport_id = s.sport_id
                        WHERE ps.student_id IN ({placeholders}) AND ps.sport_id = ?
                        ORDER BY ps.date DESC, ps.session_id DESC
                        LIMIT 20
                    """, list(authorized_student_ids) + [coach_sport_id])
                    recent_activity = [dict(r) for r in cursor.fetchall()]
                else:
                    cursor.execute(f"""
                        SELECT p.description, COUNT(p.problem_id) as freq, COUNT(DISTINCT ps.student_id) as athlete_count
                        FROM problems p
                        JOIN practice_sessions ps ON p.session_id = ps.session_id
                        WHERE ps.student_id IN ({placeholders})
                        GROUP BY p.description
                        ORDER BY freq DESC
                        LIMIT 10
                    """, list(authorized_student_ids))
                    team_problems = [dict(r) for r in cursor.fetchall()]

                    cursor.execute(f"""
                        SELECT ps.session_id, ps.student_id, u.name as student_name,
                               ps.sport_id, s.name as sport_name, ps.date, ps.duration_minutes,
                               ps.intensity, ps.training_type, ps.training_area, ps.coach_rating, ps.notes
                        FROM practice_sessions ps
                        JOIN users u ON ps.student_id = u.user_id
                        JOIN sports s ON ps.sport_id = s.sport_id
                        WHERE ps.student_id IN ({placeholders})
                        ORDER BY ps.date DESC, ps.session_id DESC
                        LIMIT 20
                    """, list(authorized_student_ids))
                    recent_activity = [dict(r) for r in cursor.fetchall()]

        return {
            "role": "COACH",
            "profile": coach_profile,
            "coach_sport_id": coach_sport_id,
            "coach_sport_name": coach_sport_name or coach_profile.get("coaching_specialization"),
            "connected_students_count": len(connected_students),
            "connected_students": students_summary,
            "team_problems": team_problems,
            "recent_activity": recent_activity,
            "target_student_id": target_student_id,
            "target_student_details": target_student_details
        }


class ConversationManager:
    """
    Manages multi-turn conversation persistence in SQLite database.
    """

    @staticmethod
    def get_or_create_conversation(
        user_id: int, 
        role: str, 
        conversation_id: Optional[str] = None, 
        sport_id: Optional[int] = None,
        student_id: Optional[int] = None,
        initial_message: str = ""
    ) -> Tuple[str, str]:
        with db_session() as conn:
            cursor = conn.cursor()

            if conversation_id:
                cursor.execute("""
                    SELECT conversation_id, title FROM ai_conversations
                    WHERE conversation_id = ? AND user_id = ?
                """, (conversation_id, user_id))
                existing = cursor.fetchone()
                if existing:
                    return existing["conversation_id"], existing["title"]

            # Create new conversation
            new_id = f"conv_{uuid.uuid4().hex[:12]}"
            title = initial_message.strip()[:40] if initial_message.strip() else "Sports Performance Chat"
            if len(initial_message.strip()) > 40:
                title += "..."

            cursor.execute("""
                INSERT INTO ai_conversations (conversation_id, user_id, title, role, sport_id, student_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (new_id, user_id, title, role, sport_id, student_id))

            return new_id, title

    @staticmethod
    def save_message(
        conversation_id: str, 
        sender: str, 
        message: str, 
        message_type: str = "text",
        sources: Optional[List[str]] = None,
        suggested_questions: Optional[List[str]] = None
    ):
        with db_session() as conn:
            cursor = conn.cursor()
            sources_json = json.dumps(sources or [])
            suggestions_json = json.dumps(suggested_questions or [])

            cursor.execute("""
                INSERT INTO ai_messages (conversation_id, sender, message, message_type, sources, suggested_questions)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (conversation_id, sender, message, message_type, sources_json, suggestions_json))

            cursor.execute("""
                UPDATE ai_conversations SET updated_at = CURRENT_TIMESTAMP
                WHERE conversation_id = ?
            """, (conversation_id,))

    @staticmethod
    def get_conversation_history(conversation_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        with db_session() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT message_id, conversation_id, sender, message, message_type, 
                       sources, suggested_questions, created_at
                FROM ai_messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC, message_id ASC
                LIMIT ?
            """, (conversation_id, limit))
            rows = cursor.fetchall()
            messages = []
            for r in rows:
                m = dict(r)
                try:
                    m["sources"] = json.loads(m["sources"]) if m.get("sources") else []
                except Exception:
                    m["sources"] = []
                try:
                    m["suggested_questions"] = json.loads(m["suggested_questions"]) if m.get("suggested_questions") else []
                except Exception:
                    m["suggested_questions"] = []
                messages.append(m)
            return messages


class AthletIQAskAIEngine:
    """
    Main Conversational AI Engine.
    Handles Student Performance Coach and Coach Assistant personas with
    strict data grounding, multi-turn conversational memory, sports domain intelligence,
    voice interaction support, and intelligent multi-model external LLM integration.
    """

    @staticmethod
    def process_chat(
        user: Dict[str, Any],
        message: str,
        conversation_id: Optional[str] = None,
        sport_id: Optional[int] = None,
        student_id: Optional[int] = None,
        voice_mode: bool = False
    ) -> Dict[str, Any]:
        user_id = user["user_id"]
        role = user["role"].upper()

        # 1. Build AthletIQ Context based on Role & Authorization
        if role == "STUDENT":
            context = AthletIQContextBuilder.build_student_context(user_id, sport_id)
        elif role == "COACH":
            context = AthletIQContextBuilder.build_coach_context(user_id, target_student_id=student_id, sport_id=sport_id)
        else:
            raise ValueError(f"Unknown user role: {role}")

        # 2. Get or create conversation
        conv_id, title = ConversationManager.get_or_create_conversation(
            user_id=user_id,
            role=role,
            conversation_id=conversation_id,
            sport_id=sport_id,
            student_id=student_id,
            initial_message=message
        )

        # 3. Fetch past conversation turns for memory
        history = ConversationManager.get_conversation_history(conv_id, limit=8)

        # 4. Save User Message
        ConversationManager.save_message(
            conversation_id=conv_id,
            sender="user",
            message=message,
            message_type="voice" if voice_mode else "text"
        )

        # 5. Generate AI Response using either External LLM or Built-in Grounded Intelligence
        response_text, sources, suggested_questions = AthletIQAskAIEngine._generate_response(
            role=role,
            user_message=message,
            context=context,
            history=history,
            voice_mode=voice_mode
        )

        # 6. Save AI Response
        ConversationManager.save_message(
            conversation_id=conv_id,
            sender="assistant",
            message=response_text,
            message_type="text",
            sources=sources,
            suggested_questions=suggested_questions
        )

        return {
            "message": response_text,
            "role": role,
            "conversation_id": conv_id,
            "title": title,
            "sources": sources,
            "suggested_questions": suggested_questions,
            "voice_mode": voice_mode
        }

    @staticmethod
    def _generate_response(
        role: str,
        user_message: str,
        context: Dict[str, Any],
        history: List[Dict[str, Any]],
        voice_mode: bool = False
    ) -> Tuple[str, List[str], List[str]]:
        """
        Attempts external LLM call if an API key is configured (Gemini, Groq, OpenAI, or Custom),
        otherwise falls back seamlessly to the domain-grounded Sports Intelligence Engine.
        """
        gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        groq_key = os.getenv("GROQ_API_KEY")
        openai_key = os.getenv("OPENAI_API_KEY")
        custom_endpoint = os.getenv("AI_API_ENDPOINT")
        custom_key = os.getenv("AI_API_KEY")

        # 1. Google Gemini API
        if gemini_key:
            try:
                res = AthletIQAskAIEngine._call_gemini_llm(gemini_key, role, user_message, context, history)
                if res:
                    return res
            except Exception as e:
                print(f"Warning: Gemini API call failed: {e}. Falling back to internal engine.")

        # 2. Groq API
        if groq_key:
            try:
                res = AthletIQAskAIEngine._call_openai_compatible_llm(
                    endpoint="https://api.groq.com/openai/v1/chat/completions",
                    api_key=groq_key,
                    model=os.getenv("AI_MODEL", "llama-3.3-70b-versatile"),
                    role=role,
                    user_message=user_message,
                    context=context,
                    history=history
                )
                if res:
                    return res
            except Exception as e:
                print(f"Warning: Groq API call failed: {e}. Falling back to internal engine.")

        # 3. OpenAI API
        if openai_key:
            try:
                res = AthletIQAskAIEngine._call_openai_compatible_llm(
                    endpoint="https://api.openai.com/v1/chat/completions",
                    api_key=openai_key,
                    model=os.getenv("AI_MODEL", "gpt-4o-mini"),
                    role=role,
                    user_message=user_message,
                    context=context,
                    history=history
                )
                if res:
                    return res
            except Exception as e:
                print(f"Warning: OpenAI API call failed: {e}. Falling back to internal engine.")

        # 4. Custom OpenAI-compatible Endpoint
        if custom_endpoint and (custom_key or openai_key):
            try:
                res = AthletIQAskAIEngine._call_openai_compatible_llm(
                    endpoint=custom_endpoint,
                    api_key=custom_key or openai_key,
                    model=os.getenv("AI_MODEL", "gpt-4o-mini"),
                    role=role,
                    user_message=user_message,
                    context=context,
                    history=history
                )
                if res:
                    return res
            except Exception as e:
                print(f"Warning: Custom LLM call failed: {e}. Falling back to internal engine.")

        # Fallback to Built-in Grounded Domain Engine
        return AthletIQAskAIEngine._generate_grounded_response(
            role=role,
            user_message=user_message,
            context=context,
            history=history,
            voice_mode=voice_mode
        )

    @staticmethod
    def _call_gemini_llm(
        api_key: str,
        role: str,
        user_message: str,
        context: Dict[str, Any],
        history: List[Dict[str, Any]]
    ) -> Optional[Tuple[str, List[str], List[str]]]:
        model = os.getenv("AI_MODEL", "gemini-1.5-flash")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

        system_instruction = (
            f"You are AthletIQ AI, an elite sports performance assistant integrated into AthletIQ. "
            f"Persona: {'Student Performance Coach' if role == 'STUDENT' else 'Coach Assistant'}. "
            f"Context: {json.dumps(context, default=str)}. "
            f"Provide a helpful, precise answer in clear markdown. Distinguish recorded stats from advice."
        )

        history_lines = []
        for h in history[-6:]:
            speaker = "User" if h["sender"] == "user" else "Assistant"
            history_lines.append(f"{speaker}: {h['message']}")
        history_text = "\n".join(history_lines)

        prompt = f"{system_instruction}\n\nConversation History:\n{history_text}\n\nUser Question: {user_message}"

        payload = {
            "contents": [
                {
                    "parts": [{"text": prompt}]
                }
            ],
            "generationConfig": {
                "temperature": 0.3,
                "maxOutputTokens": 1000
            }
        }

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )

        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            candidate = data.get("candidates", [{}])[0]
            parts = candidate.get("content", {}).get("parts", [{}])
            reply = parts[0].get("text", "").strip() if parts else ""
            if reply:
                return reply, ["AthletIQ Intelligence", "Gemini AI"], ["What should I practice next?", "Analyze my weakest area"]
        return None

    @staticmethod
    def _call_openai_compatible_llm(
        endpoint: str,
        api_key: str,
        model: str,
        role: str,
        user_message: str,
        context: Dict[str, Any],
        history: List[Dict[str, Any]]
    ) -> Optional[Tuple[str, List[str], List[str]]]:
        system_prompt = f"""
You are AthletIQ AI, an elite sports performance assistant integrated into AthletIQ.
Your persona: {'AthletIQ Student Performance Coach' if role == 'STUDENT' else 'AthletIQ Coach Assistant'}.

GUIDELINES:
1. Ground answers in the provided AthletIQ Context when the question is about personal records or athletes.
2. For general sports questions (rules, fitness, nutrition, drills), provide authoritative, practical coaching instructions.
3. Distinguish actual recorded data from general recommendations.
4. Be concise, professional, encouraging, and actionable.

ATHLETIQ CONTEXT:
{json.dumps(context, default=str)}
"""
        messages_payload = [{"role": "system", "content": system_prompt}]
        for h in history[-6:]:
            m_role = "user" if h["sender"] == "user" else "assistant"
            messages_payload.append({"role": m_role, "content": h["message"]})
        messages_payload.append({"role": "user", "content": user_message})

        req_body = {
            "model": model,
            "messages": messages_payload,
            "temperature": 0.3
        }

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(req_body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}"
            },
            method="POST"
        )

        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"].strip()
            return content, ["AthletIQ Analytics"], ["What should I practice next?", "What is my weakest area?"]

    # =========================================================================
    # BUILT-IN GROUNDED INTELLIGENCE ENGINE
    # =========================================================================
    @staticmethod
    def _generate_grounded_response(
        role: str,
        user_message: str,
        context: Dict[str, Any],
        history: List[Dict[str, Any]],
        voice_mode: bool = False
    ) -> Tuple[str, List[str], List[str]]:
        msg_lower = user_message.lower().strip()

        if role == "STUDENT":
            return AthletIQAskAIEngine._handle_student_query(msg_lower, user_message, context, history, voice_mode)
        else:
            return AthletIQAskAIEngine._handle_coach_query(msg_lower, user_message, context, history, voice_mode)

    @staticmethod
    def _handle_student_query(
        msg_lower: str,
        raw_message: str,
        context: Dict[str, Any],
        history: List[Dict[str, Any]],
        voice_mode: bool
    ) -> Tuple[str, List[str], List[str]]:
        profile = context["profile"]
        student_name = profile.get("name", "Athlete")
        sessions = context.get("sessions", [])
        session_count = context.get("session_count", 0)
        total_hours = context.get("total_practice_hours", 0.0)
        avg_rating = context.get("average_rating")
        trajectory = context.get("rating_trajectory_pct", 0.0)
        metrics_summary = context.get("metrics_summary", {})
        recurring_problems = context.get("recurring_problems", [])
        goals = context.get("goals", [])
        ai_recs = context.get("ai_recommendations", [])
        coach_feedbacks = context.get("coach_feedbacks", [])
        enrolled_sports = context.get("enrolled_sports", [])

        # Detect active sport name
        sport_names = [s["sport_name"] for s in enrolled_sports]
        active_sport_name = profile.get("preferred_sport") or (sport_names[0] if sport_names else "Sports")
        for sp in enrolled_sports:
            if sp["sport_name"].lower() in msg_lower:
                active_sport_name = sp["sport_name"]
                break

        # Also detect common sports mentioned directly in user message
        common_sports = ["cricket", "football", "basketball", "badminton", "tennis", "volleyball", "swimming", "athletics", "chess", "table tennis", "baseball", "golf", "archery"]
        for sp_name in common_sports:
            if sp_name in msg_lower:
                active_sport_name = sp_name.title()
                break

        sources: List[str] = []
        suggested: List[str] = []

        # -----------------------------------------------------------------
        # 1. MULTI-TURN CONTEXT & AFFIRMATIONS ("yes", "sure", "ok", "proceed")
        # -----------------------------------------------------------------
        last_bot_msg = ""
        for h in reversed(history):
            if h["sender"] == "assistant":
                last_bot_msg = h["message"].lower()
                break

        affirmative_words = ["yes", "yeah", "sure", "ok", "okay", "please", "go ahead", "do it", "generate it", "create plan", "show me", "tell me more"]
        is_short_affirmation = any(msg_lower == w or msg_lower.startswith(w + " ") for w in affirmative_words)

        if is_short_affirmation and last_bot_msg:
            if "practice plan" in last_bot_msg or "drill" in last_bot_msg:
                # User agreed to practice plan
                focus_area = recurring_problems[0][0] if recurring_problems else f"{active_sport_name} Technical Precision"
                sources.extend(["Practice History", "AI Drill Generator"])
                msg = (
                    f"Here is your customized **30-Minute {active_sport_name} Targeted Training Plan**:\n\n"
                    f"🎯 **Primary Objective:** Address *{focus_area}* and sharpen execution under fatigue.\n\n"
                    f"⏱️ **Structured Schedule:**\n"
                    f"1. **00–05 mins — Dynamic Warm-up & Agility:**\n"
                    f"   • High knees, lateral shuffles, ankle hops, and sport-specific mobility rotations.\n"
                    f"2. **05–15 mins — Technical Drill Focus ({focus_area}):**\n"
                    f"   • Perform 3 sets of 12 controlled repetitions with dedicated focus on body balance, footwork alignment, and release.\n"
                    f"3. **15–25 mins — High-Intensity Pressure Simulation:**\n"
                    f"   • Execute match-scenario sets with a 15-second recovery window. Target at least 80% accuracy.\n"
                    f"4. **25–30 mins — Cool-Down & Metric Recording:**\n"
                    f"   • Static stretching, deep breathing, and log your reps and errors in AthletIQ **Record Practice**.\n\n"
                    f"💡 **Coaching Cue:** Do not rush repetitions; maintain balance throughout the entire motion."
                )
                suggested = ["What is my strongest metric?", "What did my coach say?", "How close am I to my goal?"]
                return msg, sources, suggested

            if "weakness" in last_bot_msg or "struggle" in last_bot_msg:
                sources.extend(["Problems Log", "AI Recommendations"])
                top_prob = recurring_problems[0][0] if recurring_problems else "consistent repetition"
                msg = (
                    f"Let's break down your main struggle: **{top_prob}**.\n\n"
                    f"**Why this happens:** In {active_sport_name}, this typically stems from rushed foot placement or inconsistent body posture at point of contact/execution.\n\n"
                    f"**Action Steps:**\n"
                    f"1. Break down the movement into slow-motion rehearsals without ball/equipment.\n"
                    f"2. Practice 50 deliberate repetitions in front of a mirror or camera.\n"
                    f"3. Ask your coach to review your body posture during your next practice session."
                )
                suggested = ["Give me a 30-minute practice plan", "What are my other stats?", "How do I log this session?"]
                return msg, sources, suggested

        # -----------------------------------------------------------------
        # 2. CONVERSATIONAL GREETINGS & READINESS CHECK
        # -----------------------------------------------------------------
        greeting_words = ["can you respond", "respond me", "respond", "are you there", "hello", "hi", "hey", "good morning", "good afternoon", "good evening", "greetings", "ping", "test", "who are you", "what can you do", "help me"]
        if any(w in msg_lower for w in greeting_words) and len(msg_lower.split()) <= 6:
            sources.append("AthletIQ Assistant")
            session_info = f"You have **{session_count} logged sessions** ({total_hours} hrs) in **{active_sport_name}**." if session_count > 0 else f"You are set up for **{active_sport_name}**."
            msg = (
                f"Hello **{student_name}**! Yes, I am here and ready to help you.\n\n"
                f"{session_info}\n\n"
                f"Here is what you can ask me anytime:\n"
                f"• **Your Performance:** *\"What are my weaknesses?\"*, *\"What was my last session?\"*, *\"What is my coach rating?\"*\n"
                f"• **Practice & Drills:** *\"What should I practice today?\"*, *\"Give me a 30-minute workout plan\"*\n"
                f"• **Sport Mastery:** Ask rules, techniques, footwork, or tactics for **{active_sport_name}**\n"
                f"• **Fitness & Nutrition:** Ask about stamina, agility, vertical jump, diet, or recovery\n"
                f"• **AthletIQ Guide:** Ask *\"How do I record practice?\"* or *\"How do I connect with a coach?\"*\n\n"
                f"What would you like to work on right now?"
            )
            suggested = (
                ["What are my weaknesses?", "What should I practice today?", "What was my last session?"]
                if session_count > 0 else
                ["How do I record my first practice?", "What drills should I start with?", "Give me a workout for my sport"]
            )
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 3. PLATFORM HOW-TO & NAVIGATION
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["how to log", "how do i log", "how to record", "how do i record", "record practice", "where to log", "enter practice", "log session"]):
            sources.append("AthletIQ User Guide")
            msg = (
                f"Here is how to log your practice sessions in AthletIQ:\n\n"
                f"1. Click on **Record Practice** in the left sidebar.\n"
                f"2. Select your **Sport** (e.g. {active_sport_name}), **Date**, **Duration (mins)**, and **Intensity** (Low, Medium, High, Maximum).\n"
                f"3. Select the **Training Type** (e.g. Drills, Match Play, Conditioning) and specific **Training Area**.\n"
                f"4. Enter sport-specific metrics (e.g. Accuracy, Distance, Runs, Shots, Speed).\n"
                f"5. Under **Struggles / Difficulties Encountered**, select or type any flaws you noticed.\n"
                f"6. Click **Save Practice Session**.\n\n"
                f"Once saved, AthletIQ immediately updates your analytics, rating trajectories, and AI recommendations!"
            )
            suggested = ["What metrics should I track?", "How do I connect with a coach?", "How does AI analyze my performance?"]
            return msg, sources, suggested

        if any(w in msg_lower for w in ["connect coach", "link coach", "find coach", "add coach", "coach connection"]):
            sources.append("AthletIQ User Guide")
            msg = (
                f"To connect with a coach in AthletIQ:\n\n"
                f"1. Go to **Find & Link Coach** in the sidebar.\n"
                f"2. Browse certified coaches by sport specialization and experience.\n"
                f"3. Click **Connect** to send an invite request.\n"
                f"4. Once the coach accepts, they will be able to review your recorded sessions, rate your progress, and assign tailored drills directly to your profile!"
            )
            suggested = ["How do I view coach feedback?", "How do coach ratings work?", "What should I practice today?"]
            return msg, sources, suggested

        if any(w in msg_lower for w in ["pdf report", "download report", "export report", "print report"]):
            sources.append("AthletIQ User Guide")
            msg = (
                f"To generate and download your official AthletIQ Performance PDF Report:\n\n"
                f"1. Click on **Export & Reports** (or PDF Reports) in your navigation.\n"
                f"2. Select your sport and desired date range.\n"
                f"3. Click **Generate PDF Report**.\n"
                f"The report includes your comprehensive practice history, coach ratings, AI recommendations, and performance trends in an official formatted document."
            )
            suggested = ["What are my current stats?", "How close am I to my goal?", "What are my recurring struggles?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 4. WEAKNESSES / STRUGGLES / PROBLEMS
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["weakness", "struggle", "problem", "fault", "flaw", "issue", "worst", "lowest", "improve on", "trouble", "hard for me"]):
            sources.extend(["Practice History", "Problems Log", "AI Recommendations"])
            if recurring_problems:
                top_prob, count = recurring_problems[0]
                secondary = f" Secondary struggle: '{recurring_problems[1][0]}' ({recurring_problems[1][1]} times)." if len(recurring_problems) > 1 else ""

                msg = (
                    f"Based on your **{session_count} recorded practice sessions** in **{active_sport_name}**, here is your weakness breakdown:\n\n"
                    f"🎯 **Primary Identified Flaw:** **{top_prob}**\n"
                    f"• Logged in **{count} session{'s' if count > 1 else ''}** ({round((count / session_count) * 100)}% of your training).\n"
                    f"{secondary}\n\n"
                )

                matched_rec = next((r for r in ai_recs if top_prob.lower() in r.get("detected_issue", "").lower() or top_prob.lower() in r.get("title", "").lower()), None)
                if matched_rec:
                    msg += (
                        f"**AthletIQ AI Recommended Fix:**\n"
                        f"{matched_rec['recommendation_text']}\n\n"
                        f"• **Priority:** {matched_rec['priority']}\n"
                    )
                    if matched_rec.get("coach_suggestion"):
                        msg += f"• **Coach Advice:** \"{matched_rec['coach_suggestion']}\"\n\n"
                else:
                    msg += (
                        f"**Recommended Corrective Action:**\n"
                        f"Dedicate the first 15–20 minutes of your upcoming workouts strictly to isolated drills targeting **'{top_prob}'** before moving to match play.\n\n"
                    )

                msg += f"Would you like me to generate a 30-minute practice plan to resolve this?"
            elif session_count > 0:
                msg = (
                    f"Great news, **{student_name}**! You have not logged any critical problems or recurring struggles across your **{session_count} practice sessions** ({total_hours} hrs) in **{active_sport_name}**.\n\n"
                    f"Your training execution has been solid. To keep progressing, consider increasing drill intensity, shortening recovery intervals, or testing your skills under competitive match conditions."
                )
            else:
                msg = (
                    f"You have not recorded any practice sessions with logged struggles yet, **{student_name}**.\n\n"
                    f"When you log workouts in **Record Practice**, be sure to note any technical difficulties (e.g., footwork, timing, accuracy, stamina) so AthletIQ can track patterns and suggest fixes.\n\n"
                    f"In the meantime, what specific area of **{active_sport_name}** do you feel you want to improve most?"
                )

            suggested = [
                "Give me a 30-minute practice plan for this weakness",
                "What is my latest recorded session?",
                "How is my coach rating progression?"
            ]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 5. RECENT SESSION / LATEST WORKOUT INQUIRY
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["last session", "recent session", "latest session", "recent workout", "last workout", "yesterday", "what did i do", "latest practice"]):
            sources.extend(["Practice History", "Session Records"])
            if sessions:
                last_s = sessions[-1]
                rating_str = f"{last_s['coach_rating']}/10" if last_s.get("coach_rating") else "Pending coach rating"
                probs_str = ", ".join([p["description"] for p in last_s.get("problems", [])]) if last_s.get("problems") else "None logged (Clean session)"
                
                metrics_lines = []
                for m in last_s.get("metrics", []):
                    metrics_lines.append(f"• **{m['metric_name'].replace('_', ' ').title()}:** {m['metric_value']} {m['metric_unit']}")
                metrics_text = "\n".join(metrics_lines) if metrics_lines else "• General practice execution recorded."

                msg = (
                    f"Here are the details from your **Latest Recorded Practice Session**:\n\n"
                    f"📅 **Date:** {last_s['date']} | **Sport:** {last_s['sport_name']}\n"
                    f"⏱️ **Duration:** {last_s['duration_minutes']} minutes | **Intensity:** {last_s['intensity']}\n"
                    f"🎯 **Focus Area:** {last_s['training_type'].replace('_', ' ')} ({last_s.get('training_area') or 'General'})\n"
                    f"⭐ **Coach Rating:** {rating_str}\n\n"
                    f"📊 **Recorded Metrics:**\n{metrics_text}\n\n"
                    f"⚠️ **Struggles Encountered:** {probs_str}\n"
                )
                if last_s.get("notes"):
                    msg += f"📝 **Notes:** \"{last_s['notes']}\"\n"
            else:
                msg = (
                    f"You don't have any recorded practice sessions yet, **{student_name}**.\n\n"
                    f"Go to **Record Practice** in the sidebar to log your first workout, metrics, and coach feedback!"
                )

            suggested = ["What should I practice today?", "What is my biggest weakness?", "How close am I to my goal?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 6. SPECIFIC METRICS & STATS (Ratings, Hours, Count)
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["how many sessions", "how many hours", "total hours", "practice time", "total time", "my stats"]):
            sources.extend(["Practice History", "Performance Analytics"])
            sport_breakdown = {}
            for s in sessions:
                sp = s["sport_name"]
                sport_breakdown[sp] = sport_breakdown.get(sp, 0) + s["duration_minutes"]

            breakdown_lines = [f"• **{sp}:** {round(mins / 60.0, 1)} hours" for sp, mins in sport_breakdown.items()]
            breakdown_text = "\n".join(breakdown_lines) if breakdown_lines else f"• {active_sport_name}: 0 hours"

            msg = (
                f"Here is your **AthletIQ Practice Volume Summary** ({student_name}):\n\n"
                f"• **Total Recorded Sessions:** **{session_count}** workouts\n"
                f"• **Total Practice Time:** **{total_hours}** hours ({session_count * 60 if session_count else 0} minutes approx)\n"
                f"• **Sport Breakdown:**\n{breakdown_text}\n\n"
                f"Consistent practice volume is the foundation of high-level athletic performance!"
            )
            suggested = ["What is my average coach rating?", "What are my recurring struggles?", "What should I practice today?"]
            return msg, sources, suggested

        if any(w in msg_lower for w in ["rating", "coach rating", "score", "trajectory", "improvement", "progression"]):
            sources.extend(["Coach Ratings", "Performance Analytics"])
            if session_count > 0 and avg_rating is not None:
                traj_sign = "+" if trajectory > 0 else ""
                traj_str = f"{traj_sign}{trajectory}%" if trajectory != 0 else "Stable"
                ratings_list = [s["coach_rating"] for s in sessions if s.get("coach_rating")]
                highest = max(ratings_list) if ratings_list else avg_rating
                recent = ratings_list[-1] if ratings_list else avg_rating

                msg = (
                    f"Here is your **Coach Rating & Evaluation Analysis** for **{active_sport_name}**:\n\n"
                    f"⭐ **Average Rating:** **{avg_rating}/10** across {len(ratings_list)} evaluated sessions\n"
                    f"📈 **Recent Rating:** **{recent}/10**\n"
                    f"🏆 **Highest Rating:** **{highest}/10**\n"
                    f"📊 **Trajectory Trend:** **{traj_str}** moving trajectory\n\n"
                )
                if trajectory > 5:
                    msg += "🔥 Excellent upward momentum! Your technical execution is visibly improving in coach assessments."
                elif trajectory < -5:
                    msg += "⚠️ Your recent ratings reflect added technical challenges or fatigue. Focus on foundational drills in your next 2 sessions."
                else:
                    msg += "👍 Your performance consistency is steady. Adding structured intensity will push your ratings into elite territory."
            elif session_count > 0:
                msg = (
                    f"You have **{session_count} recorded sessions**, but your coach hasn't entered numerical ratings yet.\n\n"
                    f"Ask your coach to review your sessions in the **Coach Portal** to unlock rating trajectories and progression scores!"
                )
            else:
                msg = f"You don't have any rated sessions yet. Log your workouts and link with a coach to start receiving performance scores."

            suggested = ["What should I practice today?", "What is my biggest weakness?", "Summarize my practice hours"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 7. PRACTICE PLAN / WHAT TO PRACTICE TODAY / DRILLS
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["plan", "practice today", "what to practice", "routine", "schedule", "drill", "exercise", "workout", "tomorrow", "training routine"]):
            sources.extend(["AI Recommendations", "Coach Feedback", "Practice History"])

            focus_topic = recurring_problems[0][0] if recurring_problems else f"{active_sport_name} Core Fundamentals"
            top_rec = ai_recs[0] if ai_recs else None
            top_fb = coach_feedbacks[0] if coach_feedbacks else None
            drill_name = (top_fb and top_fb.get("recommended_drill")) or (top_rec and top_rec.get("title")) or f"High-Repetition {active_sport_name} Skill Drill"

            msg = (
                f"Here is your personalized **30-Minute {active_sport_name} Practice Plan**:\n\n"
                f"🎯 **Session Focus:** *{focus_topic}*\n\n"
                f"⏱️ **Structured Routine:**\n"
                f"1. **00–05 mins — Dynamic Warm-up & Agility:**\n"
                f"   • High knees, butt kicks, lateral shuffles, and dynamic joint mobility rotations.\n"
                f"2. **05–15 mins — Primary Technical Drill:**\n"
                f"   • **Drill:** **{drill_name}**\n"
                f"   • Focus on controlled repetition, proper balance, and biomechanics rather than speed.\n"
                f"3. **15–25 mins — Game Situation & Pressure Phase:**\n"
                f"   • Simulate match intensity with a timer. Aim for >80% error-free execution under pressure.\n"
                f"4. **25–30 mins — Cool Down & Log Session:**\n"
                f"   • Static stretching, heart rate recovery, and record your performance metrics in AthletIQ.\n\n"
                f"💡 **Key Coaching Cue:** Keep your core engaged and maintain consistent follow-through."
            )
            suggested = ["What is my biggest weakness?", "What are my practice stats?", "How close am I to my goal?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 8. GOALS PROGRESS
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["goal", "target", "deadline", "milestone", "reach my target", "on track"]):
            sources.extend(["Goals Tracking", "Practice History"])
            if goals:
                active_goals = [g for g in goals if g.get("status") != "COMPLETED"]
                g = active_goals[0] if active_goals else goals[0]

                curr = g.get("current_value", 0)
                tgt = g.get("target_value", 1)
                unit = g.get("unit", "")
                pct = min(100.0, round((curr / tgt * 100), 1)) if tgt > 0 else 0.0

                msg = (
                    f"Here is your active goal progress for **{g['sport_name']}**:\n\n"
                    f"🎯 **Goal:** **{g['title']}**\n"
                    f"• **Current Progress:** **{curr} {unit}** / Target: **{tgt} {unit}** ({pct}% Completed)\n"
                    f"• **Deadline:** {g['deadline']}\n"
                    f"• **Status:** {g['status'].replace('_', ' ')}\n\n"
                )
                if pct >= 100:
                    msg += "🎉 Outstanding! You have met your target. Set a new milestone in AthletIQ to keep challenging yourself!"
                elif pct >= 60:
                    msg += f"📈 You are more than halfway there ({pct}%). Maintaining your current practice volume will have you reach this before {g['deadline']}."
                else:
                    msg += f"⏳ You have completed {pct}%. Try adding 1 extra weekly training session focused directly on this metric to meet your deadline."
            else:
                msg = (
                    f"You do not have any active goals configured in AthletIQ yet, **{student_name}**.\n\n"
                    f"Setting measurable targets helps AthletIQ tailor your training recommendations. Head to **Goals Tracking** to set your first goal for **{active_sport_name}**!"
                )
            suggested = ["What should I practice today?", "What is my biggest weakness?", "How do I log a practice session?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 9. COACH FEEDBACK & ADVICE
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["coach", "feedback", "mentor", "trainer", "what did my coach say", "coach advice"]):
            sources.extend(["Coach Feedback", "Coach Ratings", "Coach Connections"])
            if coach_feedbacks:
                fb = coach_feedbacks[0]
                msg = (
                    f"Here is the latest evaluation from **Coach {fb['coach_name']}** ({fb.get('coaching_specialization', 'Sports Specialist')}):\n\n"
                    f"• **Observed Strength:** {fb.get('observed_strength') or 'Strong effort and good stamina'}\n"
                    f"• **Observed Weakness:** {fb.get('observed_weakness') or 'Needs refinement under pressure'}\n"
                    f"• **Coach Feedback:** \"{fb['feedback_text']}\"\n"
                )
                if fb.get("recommended_drill"):
                    msg += f"• **Assigned Drill:** {fb['recommended_drill']} ({fb.get('practice_duration_minutes', 20)} mins)\n"
                if fb.get("student_reply"):
                    msg += f"• **Your Reply:** \"{fb['student_reply']}\"\n"
            else:
                c_rating_text = f"{avg_rating}/10" if avg_rating else "Pending evaluations"
                msg = (
                    f"Your average coach evaluation rating across recorded sessions is **{c_rating_text}**.\n\n"
                    f"You have no formal written feedback entries from a coach yet. You can connect with certified coaches in **Find & Link Coach** to receive customized drill assignments and written evaluations."
                )
            suggested = ["What drill did my coach recommend?", "What is my biggest weakness?", "What should I practice today?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 10. AI RECOMMENDATION EXPLANATION / STUDENT RECOMMENDATIONS
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["recommendation", "better recommendations", "ai recommend", "why did ai", "explain recommendation"]):
            sources.extend(["AI Recommendations", "AI Analyses", "Performance Evidence"])
            sports_breakdown = context.get("sports_breakdown", {})
            if len(sports_breakdown) > 1:
                rec_lines = []
                for sp, data in sports_breakdown.items():
                    top_p = data.get("top_problem")
                    cnt = data.get("session_count")
                    hrs = data.get("total_hours")
                    r_val = f"{data.get('average_rating')}/10" if data.get('average_rating') else "Pending"
                    sp_rec = next((r for r in ai_recs if r.get("sport_name", "").lower() == sp.lower()), None)
                    if sp_rec:
                        rec_lines.append(
                            f"• **{sp} ({cnt} sessions, {hrs} hrs | Rating: {r_val}):**\n"
                            f"  - **Detected Issue:** {sp_rec['detected_issue']}\n"
                            f"  - **AI Recommendation:** {sp_rec['recommendation_text']}"
                        )
                    else:
                        rec_lines.append(
                            f"• **{sp} ({cnt} sessions, {hrs} hrs | Rating: {r_val}):**\n"
                            f"  - **Key Focus Area:** Address *{top_p}*.\n"
                            f"  - **Recommendation:** Perform isolated repetition sets before match play to build consistency."
                        )
                multi_rec_text = "\n\n".join(rec_lines)
                msg = (
                    f"Here are your **Targeted Performance Recommendations** across your active sports:\n\n"
                    f"{multi_rec_text}\n\n"
                    f"Maintaining isolated drills for each sport prevents cross-sport technical interference."
                )
            elif ai_recs:
                rec = ai_recs[0]
                msg = (
                    f"Here is the breakdown of your latest **AthletIQ AI Recommendation** for **{rec['sport_name']}**:\n\n"
                    f"📌 **Recommendation:** **{rec['title']}** (Priority: {rec['priority']})\n"
                    f"🔍 **Detected Issue:** {rec['detected_issue']}\n"
                    f"📊 **Data Evidence:** {rec['evidence']}\n\n"
                    f"🎯 **Action Plan:**\n{rec['recommendation_text']}\n\n"
                )
                if rec.get("suggested_goal"):
                    msg += f"🏆 **Suggested Milestone:** {rec['suggested_goal']}\n\n"
                if rec.get("coach_suggestion"):
                    msg += f"👨‍🏫 **Coach Feedback:** \"{rec['coach_suggestion']}\"\n\n"
            else:
                msg = "You have not generated any AI recommendations yet. Log at least 1-2 practice sessions with specific metrics and struggles to unlock targeted AI analysis!"
            suggested = ["Give me a practice plan for this", "What is my biggest weakness?", "How do I log a session?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 11. SPORT-SPECIFIC TECHNIQUES, RULES & MECHANICS
        # -----------------------------------------------------------------
        # Volleyball
        if any(w in msg_lower for w in ["volleyball", "volley ball", "spike", "spiking", "libero", "bump", "digging", "jump serve"]):
            sources.append("Volleyball Performance Guide")
            if any(w in msg_lower for w in ["spike", "spiking", "smash"]):
                msg = (
                    f"**Volleyball Spiking Mechanics & Form Guide:**\n\n"
                    f"1. **Approach Footwork (4-step / 3-step):**\n"
                    f"   • For right-handers: Right (small step), Left (longer step for speed), Right-Left (quick plant & explosive brake).\n"
                    f"2. **Arm Swing & Loading:**\n"
                    f"   • Draw both arms back during plant, swing upwards together for maximum jump height (dynamic transfer).\n"
                    f"   • Draw hitting elbow high and back like a bow and arrow.\n"
                    f"3. **Contact Point & Wrist Snap:**\n"
                    f"   • Contact the ball at the highest peak slightly in front of your hitting shoulder.\n"
                    f"   • Snap your wrist forcefully over the ball to generate heavy topspin.\n"
                    f"4. **Landing:**\n"
                    f"   • Land balanced on both feet with soft knees to prevent knee injuries.\n\n"
                    f"🏐 **Practice Drill:** 3 sets of 15 wall-spike repetitions focusing strictly on high-point wrist snap."
                )
            elif any(w in msg_lower for w in ["rule", "rules", "how to play"]):
                msg = (
                    f"**Official Volleyball Rules Summary:**\n\n"
                    f"• **Team:** 6 players on court per team (Rotations clockwise after winning serve back).\n"
                    f"• **Touches:** Maximum 3 contacts before the ball must cross the net (Block does not count as touch in standard FIVB).\n"
                    f"• **Scoring:** Rally point scoring. Sets 1–4 played to 25 points (win by 2); Set 5 played to 15 points.\n"
                    f"• **Key Violations:** Net touch, crossing the centerline, double contact, lift/carry, four touches, and back-row attack fault."
                )
            else:
                msg = (
                    f"**Volleyball Technical Mastery:**\n\n"
                    f"• **Passing (Bump/Dig):** Form flat platform with forearms, bend knees, shrug shoulders, guide ball without swinging arms.\n"
                    f"• **Setting:** Soft finger pads, triangle hand shape above forehead, extend elbows and knees simultaneously.\n"
                    f"• **Serving:** Float serve (firm flat palm, no follow-through) or Jump serve (consistent toss, high contact point).\n"
                    f"• **Defense:** Low ready position on balls of feet, react after reading hitter's shoulder orientation."
                )
            suggested = ["What drill should I do next?", "How do I increase my vertical jump?", "What are the rules of volleyball?"]
            return msg, sources, suggested

        # Cricket
        if any(w in msg_lower for w in ["cricket", "batting", "bowling", "seam", "swing", "spin", "wicket", "cover drive", "yorker", "bouncer"]):
            sources.append("Cricket Performance Manual")
            if any(w in msg_lower for w in ["batting", "cover drive", "pull shot", "facing bounce"]):
                msg = (
                    f"**Cricket Batting Mechanics & Technique:**\n\n"
                    f"1. **Stance & Balance:**\n"
                    f"   • Feet shoulder-width apart, knees slightly flexed, head still directly over the middle stump.\n"
                    f"2. **Facing Bounce / Short Deliveries:**\n"
                    f"   • Get on the back foot early, get tall, roll wrists over the ball to keep it down, or sway inside the line.\n"
                    f"3. **Cover Drive Execution:**\n"
                    f"   • Lead with the front shoulder and head toward pitch of the ball. Present the full face of the bat with high front elbow.\n"
                    f"4. **Drill Routine:** 50 tennis ball drop-feed drives + 30 short-ball pull shot shadow drills against side-on mirror."
                )
            elif any(w in msg_lower for w in ["bowling", "swing", "seam", "pace", "outswing", "yorker"]):
                msg = (
                    f"**Cricket Fast Bowling & Swing Mechanics:**\n\n"
                    f"1. **Outswing Grip:**\n"
                    f"   • Seam vertical angled slightly toward first slip. Shiny side on the left (for right-arm bowler).\n"
                    f"2. **Wrist & Release Position:**\n"
                    f"   • Keep wrist upright and cocked behind the seam. Snap straight down through the target without twisting.\n"
                    f"3. **Run-up & Follow-through:**\n"
                    f"   • Consistent rhythm, powerful front-foot brace at crease, and strong driving follow-through past non-striker stump."
                )
            else:
                msg = (
                    f"**Cricket Fundamentals & Match Strategy:**\n\n"
                    f"• **Shot Selection:** Play with the line of the ball, wait for full deliveries to drive, pull or cut short balls.\n"
                    f"• **Bowling Consistency:** Target good length (6–7 meters from batting crease), build pressure with dot balls.\n"
                    f"• **Fielding:** Soft hands for slip catching, attack the ball aggressively from boundary with low center of gravity."
                )
            suggested = ["What drill should I do next?", "What is my biggest weakness?", "How do I improve my stamina?"]
            return msg, sources, suggested

        # Football / Soccer
        if any(w in msg_lower for w in ["football", "soccer", "dribbling", "passing", "shooting", "penalty", "striker", "midfield", "offside"]):
            sources.append("Football Coaching Manual")
            msg = (
                f"**Football / Soccer Performance Essentials:**\n\n"
                f"• **Dribbling:** Keep ball close using inside and outside of both feet. Keep head up to scan passing lanes.\n"
                f"• **Shooting Power & Accuracy:** Plant non-kicking foot beside the ball pointing at goal. Strike through center with laces and lock ankle.\n"
                f"• **First Touch:** Cushion the ball with the instep into space away from defender pressure.\n"
                f"• **Agility Drill:** Cone slalom drills (10 cones, 1m apart) with both feet, followed by explosive 15m sprint."
            )
            suggested = ["Give me a 30-minute practice plan", "How do I run faster?", "What should I eat before a match?"]
            return msg, sources, suggested

        # Basketball
        if any(w in msg_lower for w in ["basketball", "shooting form", "crossover", "3-pointer", "layup", "rebound", "free throw"]):
            sources.append("Basketball Development Guide")
            msg = (
                f"**Basketball Shooting & Ball Handling Guide:**\n\n"
                f"• **B.E.E.F. Shooting Mechanics:**\n"
                f"  - **B (Balance):** Feet shoulder-width, knees bent, balanced base.\n"
                f"  - **E (Eyes):** Lock onto the back of the rim.\n"
                f"  - **E (Elbow):** Directly under the ball forming a 90-degree angle.\n"
                f"  - **F (Follow-through):** High release, snap wrist, hold goose-neck finish.\n"
                f"• **Dribbling Control:** Dribble below hip level, pound the ball forcefully using finger pads, protect with off-arm."
            )
            suggested = ["How do I jump higher?", "Give me a 30-minute practice plan", "What are my practice stats?"]
            return msg, sources, suggested

        # Badminton & Tennis
        if any(w in msg_lower for w in ["badminton", "tennis", "smash", "forehand", "backhand", "serve", "racket"]):
            sources.append("Racket Sports Mechanics Guide")
            msg = (
                f"**Racket Sports Technique & Footwork:**\n\n"
                f"• **Split-Step:** Perform a gentle hop just as opponent strikes to balance on balls of feet for explosive recovery.\n"
                f"• **Forehand Stroke:** Unit turn with shoulders, drop racket head below the ball, brush upwards for topspin.\n"
                f"• **Backhand Execution:** Early shoulder turn, plant right foot (for right-handers), firm wrist through contact.\n"
                f"• **Overhead Smash:** Pronate forearm at highest contact point, transfer weight from back to front foot."
            )
            suggested = ["What drill should I do next?", "What is my biggest weakness?", "How do I improve stamina?"]
            return msg, sources, suggested

        # Athletics & Running
        if any(w in msg_lower for w in ["running", "sprint", "athletics", "100m", "marathon", "track and field", "pace"]):
            sources.append("Track & Field Performance Manual")
            msg = (
                f"**Sprinting & Endurance Running Mechanics:**\n\n"
                f"• **Acceleration / Drive Phase:** Lean forward from ankles (not hips), drive knees up, strike track beneath hips.\n"
                f"• **Upright Sprinting:** Tall posture, relaxed shoulders, open hands, powerful arm drive from chin to hip pocket.\n"
                f"• **Pacing for Endurance:** Even splits, rhythmic belly breathing (2 steps in, 2 steps out), avoid overstriding."
            )
            suggested = ["How do I run faster?", "How do I increase my stamina?", "Give me a workout plan"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 12. FITNESS, STAMINA, VERTICAL JUMP, STRENGTH
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["stamina", "endurance", "cardio", "tired", "energy"]):
            sources.append("Athletic Conditioning Guide")
            msg = (
                f"**How to Build Elite Athletic Stamina in {active_sport_name}:**\n\n"
                f"1. **High-Intensity Interval Training (HIIT):**\n"
                f"   • 30 seconds sprint / high effort, followed by 30 seconds active recovery walk. Repeat for 10–12 rounds.\n"
                f"2. **Aerobic Base Building:**\n"
                f"   • 35–45 minutes of steady Zone-2 cardio (jogging, cycling, rowing) 2 times per week to boost mitochondrial density.\n"
                f"3. **Sport-Specific Conditioning:**\n"
                f"   • Shuttle runs and multi-directional suicide drills mimicking match tempo.\n"
                f"4. **Hydration & Breathing:**\n"
                f"   • Practice rhythmic diaphragmatic breathing to oxygenate working muscles and prevent premature fatigue."
            )
            suggested = ["Give me a workout routine", "What should I eat before training?", "What are my practice stats?"]
            return msg, sources, suggested

        if any(w in msg_lower for w in ["jump higher", "vertical jump", "vertical leap", "jump height", "plyometrics"]):
            sources.append("Sports Biomechanics Manual")
            msg = (
                f"**How to Increase Your Vertical Jump for {active_sport_name}:**\n\n"
                f"1. **Plyometrics (Explosive Power):**\n"
                f"   • **Box Jumps:** 4 sets of 6 reps focusing on maximum height and soft landing.\n"
                f"   • **Depth Jumps:** Step off a 12–18 inch box and immediately explode upwards upon ground contact (minimize ground contact time).\n"
                f"2. **Lower Body Strength:**\n"
                f"   • Back squats, Bulgarian split squats, and Romanian deadlifts to build fast-twitch muscle fibers.\n"
                f"3. **Triple Extension:**\n"
                f"   • Simultaneously extend hips, knees, and ankles with coordinated arm swing.\n\n"
                f"Train jumps 2–3 times per week with at least 48 hours recovery between sessions."
            )
            suggested = ["Give me a 30-minute workout plan", "How do I prevent knee pain?", "What is my biggest weakness?"]
            return msg, sources, suggested

        if any(w in msg_lower for w in ["run faster", "speed", "acceleration", "sprint speed", "agility"]):
            sources.append("Speed & Agility Guide")
            msg = (
                f"**How to Run Faster & Improve Acceleration:**\n\n"
                f"1. **Wall Drive Drill:** Lean against a wall at 45 degrees, drive knees up forcefully, maintaining ankle dorsiflexion (3 sets of 10).\n"
                f"2. **Resisted Sprints:** Sled pushes or hill sprints (20–30m) to develop explosive ground-strike force.\n"
                f"3. **Flying 20s:** 20m build-up followed by 20m maximum velocity sprint to train top-end speed.\n"
                f"4. **Ankle Stiffness:** Jump rope for 3 rounds of 2 minutes on the balls of your feet."
            )
            suggested = ["Give me an agility drill", "What should I practice today?", "What are my practice stats?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 13. NUTRITION, HYDRATION, RECOVERY & INJURY PREVENTION
        # -----------------------------------------------------------------
        if any(w in msg_lower for w in ["diet", "food", "nutrition", "eat", "what to eat", "protein", "carbs", "hydration", "water"]):
            sources.append("Sports Nutrition Manual")
            msg = (
                f"**Athletic Nutrition & Hydration Guidelines:**\n\n"
                f"• **Pre-Workout Meal (2–3 hours before):** Complex carbohydrates (oatmeal, brown rice, whole-grain bread) with lean protein (eggs, chicken, lentils) and low fat.\n"
                f"• **Pre-Match Snack (30–45 mins before):** Quick-digesting simple carbs like a banana, dates, or energy bar.\n"
                f"• **Post-Workout Recovery (within 45 mins):** 3:1 ratio of carbohydrates to protein (e.g. whey protein smoothie with fruit, or chicken with rice) to replenish glycogen and repair muscle tissue.\n"
                f"• **Hydration:** Drink 500ml water 2 hours before training, 150–200ml every 15–20 mins during intense sessions, and replenish electrolytes in hot weather."
            )
            suggested = ["How do I improve my stamina?", "How to recover faster?", "What should I practice today?"]
            return msg, sources, suggested

        if any(w in msg_lower for w in ["injury", "cramp", "sore", "soreness", "recover", "recovery", "sleep", "pain", "warm up", "warmup", "cool down", "cooldown"]):
            sources.append("Sports Physiotherapy & Recovery")
            msg = (
                f"**Athletic Recovery & Injury Prevention Protocol:**\n\n"
                f"1. **Dynamic Warm-Up (Mandatory):** Never stretch cold muscles statically. Use leg swings, arm circles, lunges, and jog intervals before intense efforts.\n"
                f"2. **Cool-Down & Static Stretching:** 5–10 minutes of gentle jogging followed by 30-second static holds on hamstrings, quads, calves, and hips.\n"
                f"3. **Muscle Cramps & Soreness (DOMS):** Replenish sodium, potassium, and magnesium. Use gentle foam rolling and light walking.\n"
                f"4. **Sleep Hygiene:** Target 8–9 hours of deep sleep. Human Growth Hormone (HGH) is primarily released during deep sleep cycles for tissue regeneration.\n"
                f"5. **R.I.C.E. for Acute Strains:** Rest, Ice (15–20 mins), Compression, Elevation. Consult a medical professional for persistent joint or ligament pain."
            )
            suggested = ["Give me a warm-up routine", "What should I eat for recovery?", "What are my practice stats?"]
            return msg, sources, suggested

        # -----------------------------------------------------------------
        # 14. DEFAULT PERFORMANCE SUMMARY / FALLBACK
        # -----------------------------------------------------------------
        sources.extend(["Practice History", "Performance Analytics", "AI Recommendations"])
        if session_count > 0:
            rating_display = f"{avg_rating}/10" if avg_rating is not None else "Pending Rating"
            traj_sign = "+" if trajectory > 0 else ""
            traj_display = f"{traj_sign}{trajectory}%" if trajectory != 0 else "Stable"

            metric_highlights = []
            for m_name, m_data in list(metrics_summary.items())[:3]:
                change_txt = f" ({'+' if m_data['trend_delta'] > 0 else ''}{m_data['trend_delta']} {m_data['unit']})" if m_data.get('count', 0) > 1 else ""
                metric_highlights.append(f"• **{m_name.replace('_', ' ').title()}:** Average {m_data['avg']} {m_data['unit']}{change_txt}")

            metrics_text = "\n".join(metric_highlights) if metric_highlights else f"• Total practice hours: {total_hours} hrs"

            msg = (
                f"Here is your **AthletIQ Performance Summary** for **{active_sport_name}** ({student_name}):\n\n"
                f"📊 **Practice Records & Progress:**\n"
                f"• **Total Recorded Sessions:** {session_count} workouts ({total_hours} total hours)\n"
                f"• **Average Coach Rating:** {rating_display} (Trend: {traj_display})\n\n"
                f"📈 **Sport Metric Highlights:**\n"
                f"{metrics_text}\n\n"
            )

            if recurring_problems:
                msg += f"⚠️ **Identified Focus Area:** *{recurring_problems[0][0]}* (encountered {recurring_problems[0][1]} times).\n\n"

            msg += f"Ask me any specific question about your workouts, drill plans, sport rules, nutrition, or weaknesses!"
        else:
            msg = (
                f"Welcome to **AthletIQ**, {student_name}!\n\n"
                f"You are currently tracking **{active_sport_name}**. To unlock detailed performance analytics, coach evaluations, and weakness detection:\n"
                f"1. Go to **Record Practice** in the sidebar to log your training.\n"
                f"2. You can ask me anytime for training drills, rules, workout routines, nutrition tips, or platform navigation!\n\n"
                f"What would you like to explore first?"
            )

        suggested = [
            "What is my biggest weakness?",
            "What should I practice today?",
            "How close am I to my goal?",
            "Summarize my coach feedback"
        ]
        return msg, sources, suggested

    # =========================================================================
    # COACH PERSONA QUERY HANDLER
    # =========================================================================
    @staticmethod
    def _handle_coach_query(
        msg_lower: str,
        raw_message: str,
        context: Dict[str, Any],
        history: List[Dict[str, Any]],
        voice_mode: bool
    ) -> Tuple[str, List[str], List[str]]:
        coach_profile = context["profile"]
        coach_name = coach_profile.get("name", "Coach")
        coach_sport_name = context.get("coach_sport_name") or coach_profile.get("coaching_specialization")
        coach_sport_id = context.get("coach_sport_id")
        connected_students = context.get("connected_students", [])
        target_student_id = context.get("target_student_id")
        target_details = context.get("target_student_details")
        team_problems = context.get("team_problems", [])
        recent_activity = context.get("recent_activity", [])

        sources: List[str] = []
        suggested: List[str] = []

        # ----------------------------------------------------
        # COACH CASE 1: NO CONNECTED STUDENTS
        # ----------------------------------------------------
        if not connected_students:
            sources.append("Coach Connections")
            sport_focus = f"in **{coach_sport_name}**" if coach_sport_name else ""
            msg = (
                f"Hello Coach {coach_name}! You do not currently have any connected students under your supervision {sport_focus}.\n\n"
                f"When athletes find your profile and you accept their connection requests in **Connection Requests**, you will be able to:\n"
                f"• Analyze athletes' performance trends, struggles, and metric trajectories.\n"
                f"• Ask me to identify which students need the most attention.\n"
                f"• Generate targeted practice drills and training interventions.\n\n"
                f"In the meantime, feel free to ask me for {coach_sport_name or 'sports'} drills, training plans, tactical strategies, or nutrition advice!"
            )
            suggested = [
                "How do students connect with me?",
                f"Suggest training drills for {coach_sport_name or 'sports teams'}",
                "What coaching analytics does AthletIQ provide?"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH CASE 2: TODAY'S ACTIVITY / LOGIN / PRACTICE TODAY
        # ----------------------------------------------------
        today_keywords = ["today", "login", "yoday", "active today", "practice today", "who practiced", "logged today", "any student login", "did anyone practice", "any login"]
        if any(w in msg_lower for w in today_keywords):
            sources.extend(["Connected Students Roster", "Daily Activity Tracker"])
            import datetime
            today_str = datetime.date.today().strftime("%Y-%m-%d")
            today_sessions = [s for s in recent_activity if s.get("date") == today_str]
            
            lines = []
            for st in connected_students:
                s_id = st["student_id"]
                st_today = [s for s in today_sessions if s["student_id"] == s_id]
                sports_text = coach_sport_name or st.get("preferred_sport") or "Sports"
                last_d = st.get("last_practice_date") or "No sessions logged"
                if st_today:
                    sess_desc = ", ".join([f"{s['sport_name']} ({s['duration_minutes']} mins)" for s in st_today])
                    lines.append(f"• **{st['name']}** ({sports_text}): 🟢 **Practiced today!** — {sess_desc}")
                else:
                    lines.append(f"• **{st['name']}** ({sports_text}): Last recorded practice was on **{last_d}**.")

            activity_text = "\n".join(lines)
            sport_title = f"{coach_sport_name} " if coach_sport_name else ""
            if today_sessions:
                msg = (
                    f"**Student {sport_title}Activity for Today ({today_str}):**\n\n"
                    f"{activity_text}\n\n"
                    f"You have active workouts logged today! Ask me for any athlete's session breakdown or rating."
                )
            else:
                msg = (
                    f"**Student {sport_title}Activity Status for Today ({today_str}):**\n\n"
                    f"{activity_text}\n\n"
                    f"ℹ️ *No new practice sessions have been recorded today yet.* Athletes' last recorded workout dates are listed above."
                )
            suggested = [
                "Summarize my connected students recent practice and performance",
                "Which of my students needs the most attention?",
                "What are the most frequent weaknesses logged by my athletes?"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH CASE 3: RECENT PRACTICE & PERFORMANCE SUMMARY
        # ----------------------------------------------------
        summary_keywords = ["recent practice", "practice summary", "summarize recent", "performance summary of", "summarize my connected students", "recent workouts", "recent performance", "summary of my students"]
        if any(w in msg_lower for w in summary_keywords):
            sources.extend(["Practice History", "Performance Analytics", f"{coach_sport_name or 'Multi-Sport'} Logs"])
            summary_blocks = []
            for idx, st in enumerate(connected_students, 1):
                s_id = st["student_id"]
                st_recent = [s for s in recent_activity if s["student_id"] == s_id][:4]
                r_text = f"{st['average_rating']}/10" if st['average_rating'] else "Pending Rating"
                sports_disp = coach_sport_name or st.get("preferred_sport") or "Sports"
                
                recent_lines = []
                for s in st_recent:
                    r_str = f"Rating: {s['coach_rating']}/10" if s.get('coach_rating') else "Pending Rating"
                    recent_lines.append(f"     - **{s['date']}:** {s['sport_name']} ({s['duration_minutes']}m, {s['intensity']} intensity, {r_str})")
                
                recent_text = "\n".join(recent_lines) if recent_lines else "     - No practice sessions recorded yet."
                
                summary_blocks.append(
                    f"{idx}. **{st['name']}** (Specialization: **{sports_disp}**)\n"
                    f"   • **Total Training:** {st['session_count']} sessions ({st['total_practice_hours']} hrs) | Average Rating: **{r_text}**\n"
                    f"   • **Recent Sessions:**\n{recent_text}"
                )
            
            summary_output = "\n\n".join(summary_blocks)
            sport_label = f" in **{coach_sport_name}**" if coach_sport_name else ""
            msg = (
                f"Here is the **Recent Practice & Performance Summary for Your Connected Athletes**{sport_label}:\n\n"
                f"{summary_output}\n\n"
                f"Ask me about any specific athlete to review their drill plan or detailed weakness breakdown."
            )
            suggested = [
                "Which of my students needs the most attention?",
                "What are the most frequent weaknesses logged by my athletes?",
                f"What can be the better recommendations for {connected_students[0]['name']}?"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH CASE 4: MULTI-SPORT TRACKING & OTHER SPORTS INQUIRIES
        # ----------------------------------------------------
        multi_sport_keywords = ["other sport", "other sports", "adding sport", "adding other sports", "add other sports", "multi sport", "multiple sports", "different sport", "football session", "volleyball session", "cricket session"]
        if any(w in msg_lower for w in multi_sport_keywords):
            sources.extend(["Specialized Coaching Focus", "Connected Students Roster"])
            if coach_sport_name:
                msg = (
                    f"**{coach_sport_name} Coaching Focus:**\n\n"
                    f"As a specialized **{coach_sport_name} Coach**, your AthletIQ workspace, dashboard, and AI chatbot are strictly tuned to monitor and analyze your athletes in **{coach_sport_name}**.\n\n"
                    f"1. **Sport-Specific Coaching:**\n"
                    f"   • All practice sessions, performance metrics, coach ratings, and AI recommendations you view are restricted to **{coach_sport_name}**.\n"
                    f"   • Athletes may participate in other activities (such as Football, Volleyball, or Swimming), but their workouts in those disciplines are isolated so they do not conflict with your {coach_sport_name} analytics.\n\n"
                    f"2. **Targeted Technical Focus:**\n"
                    f"   • When you ask me for drill suggestions, student summaries, or weakness breakdowns, all insights strictly address **{coach_sport_name}** fundamentals (e.g. batting technique, bowling line & length, fielding agility)."
                )
            else:
                athletes_sports_lines = []
                for st in connected_students:
                    cursor_sports = st.get("sports_breakdown", [])
                    if cursor_sports:
                        sp_desc = ", ".join([f"**{sp['sport_name']}** ({sp['count']} sessions, {round(sp['mins']/60.0, 1)} hrs)" for sp in cursor_sports])
                    else:
                        sp_desc = st.get("preferred_sport") or "Unspecified"
                    athletes_sports_lines.append(f"• **{st['name']}:** {sp_desc}")

                sports_overview = "\n".join(athletes_sports_lines)
                msg = (
                    f"**Multi-Sport Tracking in AthletIQ:**\n\n"
                    f"AthletIQ tracks each sport independently:\n\n"
                    f"{sports_overview}\n\n"
                    f"Each sport has isolated metrics, ratings, and AI recommendations."
                )
            suggested = [
                "Summarize my connected students recent practice and performance",
                "What are the most frequent weaknesses logged by my athletes?",
                f"What can be the better recommendations for {connected_students[0]['name']}?"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH CASE 5: TEAM-WIDE WEAKNESSES / COMMON PROBLEMS
        # ----------------------------------------------------
        if any(w in msg_lower for w in ["frequent weaknesses", "common problems", "team weaknesses", "weaknesses logged", "struggles of my athletes"]):
            sources.extend(["Team Struggles Matrix", f"{coach_sport_name or 'Sport'} Records"])
            if team_problems:
                prob_lines = []
                for idx, tp in enumerate(team_problems[:5], 1):
                    prob_lines.append(f"{idx}. **{tp['description']}** — Logged {tp['freq']} times across {tp['athlete_count']} athlete{'s' if tp['athlete_count'] > 1 else ''}")
                team_probs_text = "\n".join(prob_lines)
                sport_label = f"in **{coach_sport_name}** " if coach_sport_name else ""
                msg = (
                    f"Here are the **Most Frequent {sport_label}Struggles Logged by Your Athletes**:\n\n"
                    f"{team_probs_text}\n\n"
                    f"🎯 **Recommended Team Strategy:**\n"
                    f"Incorporate team-wide technical breakdown stations focusing on **{team_problems[0]['description']}** during your next 2 group practice sessions."
                )
            else:
                msg = (
                    f"No recurring problems have been logged by your connected athletes in **{coach_sport_name or 'your sport'}** yet.\n\n"
                    f"Encourage your athletes to log difficulties encountered under **Record Practice** to identify systemic weaknesses."
                )
            suggested = [
                "Which of my students needs the most attention?",
                f"How is {connected_students[0]['name']} performing?",
                "Suggest a training plan and drills for my athletes"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH CASE 6: ATTENTION / PRIORITY INQUIRIES
        # (Only triggers when specifically asking for attention/priority)
        # ----------------------------------------------------
        attention_keywords = ["attention", "priority", "who needs attention", "struggling most", "needs help", "worst performing", "needs attention right now"]
        if any(w in msg_lower for w in attention_keywords):
            sources.extend(["Connected Students Roster", "Performance Analytics", "Struggles Matrix"])
            attention_students = [s for s in connected_students if s["needs_attention"]]

            summary_lines = []
            for idx, s in enumerate(connected_students, 1):
                r_text = f"{s['average_rating']}/10" if s['average_rating'] else "Pending Rating"
                status_icon = "🔴 Needs Attention" if s["needs_attention"] else "🟢 Steady Progress"
                sport_label = coach_sport_name or s.get('preferred_sport') or 'Sports'
                summary_lines.append(
                    f"{idx}. **{s['name']}** (Active in: **{sport_label}**)\n"
                    f"   • {status_icon} | {s['session_count']} sessions ({s['total_practice_hours']} hrs) | Rating: {r_text}\n"
                    f"   • Logged Struggles: {s['total_problems_logged']} | Unaddressed AI Recs: {s['unaddressed_ai_recs']}"
                )

            students_text = "\n\n".join(summary_lines)

            if attention_students:
                top_st = attention_students[0]
                sport_scope = f"in **{coach_sport_name}**" if coach_sport_name else ""
                msg = (
                    f"Based on logged performance data across your **{len(connected_students)} connected athletes** {sport_scope}, **{top_st['name']}** currently needs the most attention because of recurring logged struggles ({top_st['total_problems_logged']}) and pending AI recommendations.\n\n"
                    f"📋 **Team Attention Overview ({coach_sport_name or 'All Sports'}):**\n\n"
                    f"{students_text}\n\n"
                    f"Would you like me to analyze **{top_st['name']}** in detail and suggest a {coach_sport_name or ''} training plan?"
                )
            else:
                msg = (
                    f"All **{len(connected_students)} of your connected athletes** are progressing steadily in **{coach_sport_name or 'their training'}**.\n\n"
                    f"📋 **Team Attention Overview ({coach_sport_name or 'All Sports'}):**\n\n"
                    f"{students_text}\n\n"
                    f"Ask me about any specific athlete to review their metrics, weakness breakdown, or assign drills."
                )

            first_st_name = connected_students[0]["name"]
            suggested = [
                f"What can be the better recommendations for {first_st_name}?",
                "What are the most frequent weaknesses logged by my athletes?",
                "Summarize my connected students recent practice and performance"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH CASE 7: TARGET STUDENT SPECIFIC INQUIRY
        # ----------------------------------------------------
        matched_student = None
        # Check if coach explicitly typed a student name
        for st in connected_students:
            if st["name"].lower() in msg_lower:
                matched_student = st
                break

        # If not named in message, use target_student_id if provided
        if not matched_student and target_student_id:
            matched_student = next((s for s in connected_students if s["student_id"] == target_student_id), None)

        if matched_student:
            st_id = matched_student["student_id"]
            st_name = matched_student["name"]
            st_details = target_details if (target_details and target_student_id == st_id) else AthletIQContextBuilder.build_student_context(st_id, sport_id=coach_sport_id)

            sources.extend([f"Student Profile ({st_name})", f"{coach_sport_name or 'Sport'} Practice Records", "Struggles Log", "AI Recommendations"])

            st_sessions = st_details.get("sessions", [])
            st_problems = st_details.get("recurring_problems", [])
            st_recs = st_details.get("ai_recommendations", [])
            st_rating = st_details.get("average_rating")
            st_hours = st_details.get("total_practice_hours", 0.0)
            sports_breakdown = st_details.get("sports_breakdown", {})
            if coach_sport_name:
                sports_breakdown = {k: v for k, v in sports_breakdown.items() if coach_sport_name.lower() in k.lower()}
            rating_str = f"{st_rating}/10" if st_rating else "Pending Evaluation"

            # 7A. RECOMMENDATIONS / IMPROVEMENT SUGGESTIONS FOR STUDENT
            if any(w in msg_lower for w in ["recommendation", "recommendations", "better recommendations", "how to improve", "suggest for him", "suggest for her", "what should he", "what should she", "action plan"]):
                sources.extend(["AI Recommendations", f"{coach_sport_name or 'Sport'} Technical Interventions"])
                
                per_sport_recs = []
                for sp_name, sp_info in sports_breakdown.items():
                    top_sp_prob = sp_info["top_problem"]
                    hrs = sp_info["total_hours"]
                    cnt = sp_info["session_count"]
                    sp_r = f"{sp_info['average_rating']}/10" if sp_info["average_rating"] else "Pending"
                    
                    if "cricket" in sp_name.lower():
                        drill = "3 sets of 15 back-foot drop-ball pull shots with high elbow, still head, and controlled follow-through"
                    elif "volleyball" in sp_name.lower():
                        drill = "40 repetitions of high-toss float serves targeting deep court corners"
                    elif "football" in sp_name.lower() or "soccer" in sp_name.lower():
                        drill = "1-touch wall passing with alternating feet under a 3-minute timer"
                    else:
                        drill = f"High-repetition technical drill isolating {top_sp_prob}"

                    per_sport_recs.append(
                        f"• **{sp_name} ({cnt} sessions, {hrs} hrs | Rating: {sp_r}):**\n"
                        f"  - **Identified Flaw:** {top_sp_prob}\n"
                        f"  - **Prescribed Drill:** {drill}"
                    )

                recs_body = "\n\n".join(per_sport_recs) if per_sport_recs else f"• **{coach_sport_name or 'Technical Drill'}:** Dedicate first 15 mins to repetition of {st_problems[0][0] if st_problems else 'balance and timing'}."

                msg = (
                    f"Here are the **Targeted {coach_sport_name or 'Coaching'} Recommendations for {st_name}**:\n\n"
                    f"{recs_body}\n\n"
                    f"💡 **Coaching Priority:** Address identified mechanics before increasing intensity.\n\n"
                    f"Would you like me to draft a drill assignment or a feedback message to send to {st_name}?"
                )
                suggested = [
                    f"Draft coach feedback for {st_name}",
                    f"Suggest a training plan for {st_name}",
                    f"What are {st_name}'s biggest weaknesses?"
                ]
                return msg, sources, suggested

            # 7B. WEAKNESSES / STRUGGLES
            if any(w in msg_lower for w in ["weakness", "struggle", "problem", "fault", "issue"]):
                per_sport_probs = []
                for sp_name, sp_info in sports_breakdown.items():
                    p_list = sp_info.get("recurring_problems", [])
                    p_str = ", ".join([f"'{p[0]}' ({p[1]}x)" for p in p_list[:2]]) if p_list else "None recorded"
                    per_sport_probs.append(f"• **{sp_name}:** {p_str}")

                probs_text = "\n".join(per_sport_probs) if per_sport_probs else f"• Primary Problem: {st_problems[0][0] if st_problems else 'None'}"

                msg = (
                    f"**AthletIQ {coach_sport_name or 'Weakness'} Analysis for {st_name}:**\n\n"
                    f"{probs_text}\n\n"
                    f"• **Total {coach_sport_name or 'Practice'} Time:** {st_hours} hours across {len(st_sessions)} sessions\n"
                    f"• **Current Average Rating:** {rating_str}\n\n"
                    f"Would you like me to draft a professional drill assignment to resolve these?"
                )
                suggested = [
                    f"What can be the better recommendations for {st_name}?",
                    f"Draft coach feedback for {st_name}",
                    f"Suggest a training plan for {st_name}"
                ]
                return msg, sources, suggested

            # 7C. DRILL / TRAINING PLAN / ASSIGNMENT
            if any(w in msg_lower for w in ["drill", "assign", "plan", "training plan", "schedule"]):
                focus_sport = coach_sport_name or "Cricket"
                for sp in sports_breakdown.keys():
                    if sp.lower() in msg_lower:
                        focus_sport = sp
                        break
                
                focus_problem = sports_breakdown.get(focus_sport, {}).get("top_problem") or (st_problems[0][0] if st_problems else "Consistency & Match Play")
                msg = (
                    f"Here is a suggested **30-Minute {focus_sport} Training Plan for {st_name}**:\n\n"
                    f"🎯 **Target Area:** {focus_problem}\n\n"
                    f"⏱️ **Session Structure:**\n"
                    f"• **Warm-up (5 mins):** Sport-specific dynamic agility, footwork drills, and joint mobility.\n"
                    f"• **Technical Repetition (15 mins):** Isolated drills targeting {focus_problem} (4 sets of 10 controlled reps).\n"
                    f"• **Pressure Simulation (10 mins):** Timed match-play sets with accuracy constraints (aim for 85% success rate).\n\n"
                    f"👨‍🏫 **Draft Feedback for Athlete:**\n"
                    f"\"Good dedication in your recent sessions. Your volume is steady ({st_hours} hrs), but we need to sharpen execution in {focus_problem}. For our upcoming training, focus specifically on body alignment and controlled follow-through.\"\n\n"
                    f"Would you like to attach this drill directly to {st_name}'s profile?"
                )
                suggested = [
                    f"Draft coach feedback for {st_name}",
                    f"What can be the better recommendations for {st_name}?",
                    "Which of my students needs the most attention?"
                ]
                return msg, sources, suggested

            # 7D. FEEDBACK GENERATION
            if any(w in msg_lower for w in ["feedback", "draft feedback", "message for"]):
                focus = st_problems[0][0] if st_problems else "overall precision"
                msg = (
                    f"Here is a ready-to-use **Coach Feedback Message for {st_name}** ({coach_sport_name or 'Sport'}):\n\n"
                    f"\"Hi {st_name}, great work maintaining consistent practice across {st_hours} hours. "
                    f"Your effort is evident, and your current rating is {rating_str}. "
                    f"Our primary technical target right now is eliminating errors in **{focus}**. "
                    f"In your next session, prioritize balanced footwork and deliberate tempo before speeding up. "
                    f"Keep up the dedication!\"\n\n"
                    f"You can copy this into your feedback evaluation in the AthletIQ Coach Portal."
                )
                suggested = [
                    f"Suggest a training plan for {st_name}",
                    f"What are {st_name}'s biggest weaknesses?",
                    "Which of my students needs the most attention?"
                ]
                return msg, sources, suggested

            # 7E. STUDENT PERFORMANCE SUMMARY
            sport_lines = [f"• **{sp}:** {data['session_count']} sessions ({data['total_hours']} hrs, Rating: {data['average_rating'] or 'Pending'}/10)" for sp, data in sports_breakdown.items()]
            sports_text = "\n".join(sport_lines) if sport_lines else f"• {coach_sport_name or matched_student['preferred_sport'] or 'Cricket'}"

            msg = (
                f"**Performance Summary for {st_name}** ({coach_sport_name or 'Sport'}):\n\n"
                f"📊 **Practice Volume:**\n"
                f"{sports_text}\n\n"
                f"• **Total Recorded Sessions:** {len(st_sessions)} sessions ({st_hours} total hours)\n"
                f"• **Overall Coach Rating:** {rating_str}\n"
                f"• **Primary Struggle:** {st_problems[0][0] if st_problems else 'No recurring struggles'}\n"
                f"• **Unaddressed AI Recommendations:** {matched_student['unaddressed_ai_recs']} pending guidance\n\n"
                f"Ask me for drills, feedback drafts, or recommendations for {st_name}."
            )
            suggested = [
                f"What can be the better recommendations for {st_name}?",
                f"What are {st_name}'s biggest weaknesses?",
                f"Suggest a training plan for {st_name}",
                "Which of my students needs the most attention?"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH GENERAL SPORTS / COACHING QUERIES
        # ----------------------------------------------------
        if any(w in msg_lower for w in ["drill", "plan", "training plan", "routine", "exercise", "workout"]):
            sources.append(f"{coach_sport_name or 'Coach'} Training Vault")
            msg = (
                f"Here is a versatile **High-Performance {coach_sport_name or 'Team'} Training Structure**:\n\n"
                f"1. **Agility & Warm-Up (10 mins):** Speed ladder, dynamic hip mobility, 15m acceleration sprints.\n"
                f"2. **Positional Skill Repetitions (20 mins):** High-tempo station drills focusing on core {coach_sport_name or 'technical'} mechanics.\n"
                f"3. **Match Simulation (20 mins):** High pressure, limited errors, immediate recovery triggers.\n"
                f"4. **Tactical Reflection & Recovery (10 mins):** Cool-down jog, player self-assessment, and metric recording.\n\n"
                f"Ask me about any specific athlete to adapt this structure to their recorded weaknesses."
            )
            suggested = [
                "Which of my students needs the most attention?",
                f"How is {connected_students[0]['name']} performing?",
                "What are the most frequent weaknesses logged by my athletes?"
            ]
            return msg, sources, suggested

        # ----------------------------------------------------
        # COACH DEFAULT RESPONSE / GREETINGS
        # ----------------------------------------------------
        sources.extend(["Coach Hub", "Authorized Students"])
        first_st_name = connected_students[0]["name"] if connected_students else "your athlete"
        sport_badge = f" specialized in **{coach_sport_name}**" if coach_sport_name else ""
        msg = (
            f"Hello Coach {coach_name}! I am your **AthletIQ Coach Assistant**{sport_badge}.\n\n"
            f"You are currently supervising **{len(connected_students)} student athletes** ({', '.join([s['name'] for s in connected_students])}) in **{coach_sport_name or 'sports'}**.\n\n"
            f"Here is how I can assist your coaching workflow:\n"
            f"• **Daily Practice Check:** Ask *\"Did any students login or practice today?\"*\n"
            f"• **Recent Practice Summary:** Ask *\"Summarize my connected students recent practice and performance\"*\n"
            f"• **Priority Athlete Analysis:** Ask *\"Which of my students needs the most attention?\"*\n"
            f"• **Individual Guidance:** Ask *\"What can be the better recommendations for {first_st_name}?\"*\n"
            f"• **Drill & Feedback Drafting:** Ask *\"Suggest a training plan for {first_st_name}\"* or *\"Draft feedback for {first_st_name}\"*\n\n"
            f"What would you like to review today?"
        )
        suggested = [
            "Summarize my connected students recent practice and performance",
            "Did any of my students practice today?",
            f"What can be the better recommendations for {first_st_name}?",
            "Which of my students needs the most attention?"
        ]
        return msg, sources, suggested

