from typing import Optional, List
from fastapi import APIRouter, HTTPException, Depends, Query
from app.schemas import StudentSportCreate, SportCreate
from app.auth import get_current_user, require_student
from app.database import db_session

router = APIRouter(prefix="/api/sports", tags=["Sports Management"])

DEFAULT_SPORTS = [
    # Indoor Sports
    {"name": "Badminton", "category": "INDOOR"},
    {"name": "Basketball", "category": "INDOOR"},
    {"name": "Table Tennis", "category": "INDOOR"},
    {"name": "Chess", "category": "INDOOR"},
    {"name": "Carrom", "category": "INDOOR"},
    {"name": "Volleyball", "category": "INDOOR"},
    {"name": "Swimming", "category": "INDOOR"},
    {"name": "Boxing", "category": "INDOOR"},
    {"name": "Wrestling", "category": "INDOOR"},
    {"name": "Darts", "category": "INDOOR"},
    {"name": "Snooker", "category": "INDOOR"},
    {"name": "Billiards", "category": "INDOOR"},
    {"name": "Indoor shooting", "category": "INDOOR"},
    {"name": "Esports", "category": "INDOOR"},
    {"name": "Squash", "category": "INDOOR"},
    {"name": "Gymnastics", "category": "INDOOR"},
    {"name": "Bowling", "category": "INDOOR"},
    {"name": "Martial Arts", "category": "INDOOR"},
    {"name": "Fencing", "category": "INDOOR"},
    {"name": "Coding club", "category": "INDOOR"},
    {"name": "Music club", "category": "INDOOR"},
    {"name": "Yoga", "category": "INDOOR"},

    # Outdoor Sports
    {"name": "Badminton", "category": "OUTDOOR"},
    {"name": "Basketball", "category": "OUTDOOR"},
    {"name": "Baseball", "category": "OUTDOOR"},
    {"name": "Cricket", "category": "OUTDOOR"},
    {"name": "Football", "category": "OUTDOOR"},
    {"name": "Volleyball", "category": "OUTDOOR"},
    {"name": "Tennis", "category": "OUTDOOR"},
    {"name": "Athletics", "category": "OUTDOOR"},
    {"name": "Hockey", "category": "OUTDOOR"},
    {"name": "Kabaddi", "category": "OUTDOOR"},
    {"name": "Kho-Kho", "category": "OUTDOOR"},
    {"name": "Handball", "category": "OUTDOOR"},
    {"name": "Rugby", "category": "OUTDOOR"},
    {"name": "Archery", "category": "OUTDOOR"},
    {"name": "Swimming", "category": "OUTDOOR"},
    {"name": "Cycling", "category": "OUTDOOR"},
    {"name": "Golf", "category": "OUTDOOR"},
    {"name": "Rowing", "category": "OUTDOOR"},
    {"name": "Skating", "category": "OUTDOOR"},
    {"name": "Triathlon", "category": "OUTDOOR"}
]

@router.get("/categories")
def get_sports_categories(q: Optional[str] = None,
                          category: Optional[str] = None):
    """Returns available indoor & outdoor sports choices for selection, supporting prefix search and category filtering."""
    # Deduplicate and merge standard catalog with any existing database sports (READ-ONLY)
    merged_map = {}
    
    # 1. Add standard sports
    for s in DEFAULT_SPORTS:
        key = (s["name"].strip(), s["category"].strip().upper())
        merged_map[key] = {"name": s["name"].strip(), "category": s["category"].strip().upper()}
        
    # 2. Read existing sports from DB (read-only query)
    try:
        with db_session() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT name, category FROM sports")
            for row in cursor.fetchall():
                key = (row["name"].strip(), row["category"].strip().upper())
                if key not in merged_map:
                    merged_map[key] = {"name": row["name"].strip(), "category": row["category"].strip().upper()}
    except Exception:
        pass

    results = list(merged_map.values())

    # Filter by category if requested
    if category and category.strip():
        cat_upper = category.strip().upper()
        results = [s for s in results if s["category"] == cat_upper]

    # Filter by prefix/search query if requested
    if q and q.strip():
        query_str = q.strip().lower()
        exact_prefix_matches = []
        word_prefix_matches = []

        for s in results:
            name_lower = s["name"].lower()
            if name_lower.startswith(query_str):
                exact_prefix_matches.append(s)
            elif any(word.startswith(query_str) for word in name_lower.split() if not name_lower.startswith(query_str)):
                # Secondary matches (e.g. if typing ball and want to see Base ball, etc.)
                word_prefix_matches.append(s)

        exact_prefix_matches.sort(key=lambda x: (x["name"].lower(), x["category"]))
        word_prefix_matches.sort(key=lambda x: (x["name"].lower(), x["category"]))

        # Sports starting with the query letters always come first
        results = exact_prefix_matches if exact_prefix_matches else word_prefix_matches
    else:
        results.sort(key=lambda x: (x["name"].lower(), x["category"]))

    return results

@router.get("/student")
def get_student_sports(user: dict = Depends(require_student)):
    """Returns ONLY sports explicitly added by the logged-in student."""
    with db_session() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT ss.id as student_sport_id, s.sport_id, s.name, s.category, 
                   ss.skill_level, ss.experience_years, ss.training_goal, ss.start_date,
                   (SELECT COUNT(*) FROM practice_sessions ps WHERE ps.student_id = ? AND ps.sport_id = s.sport_id) as sessions_count
            FROM student_sports ss
            JOIN sports s ON ss.sport_id = s.sport_id
            WHERE ss.student_id = ?
            ORDER BY ss.created_at DESC
        """, (user["user_id"], user["user_id"]))
        rows = [dict(r) for r in cursor.fetchall()]
        return rows

@router.post("/student")
def add_student_sport(req: StudentSportCreate, user: dict = Depends(require_student)):
    """Allows student to select or create an indoor/outdoor sport."""
    with db_session() as conn:
        cursor = conn.cursor()
        sport_id = req.sport_id
        
        # If sport_name is provided instead of sport_id, find or insert into sports
        if not sport_id and req.sport_name:
            cursor.execute("SELECT sport_id FROM sports WHERE LOWER(name) = LOWER(?)", (req.sport_name.strip(),))
            existing = cursor.fetchone()
            if existing:
                sport_id = existing["sport_id"]
            else:
                cursor.execute("""
                    INSERT INTO sports (name, category, is_custom, created_by)
                    VALUES (?, ?, 1, ?)
                """, (req.sport_name.strip(), req.category.upper(), user["user_id"]))
                sport_id = cursor.lastrowid
                
        if not sport_id:
            raise HTTPException(status_code=400, detail="Please select or enter a valid sport name")
            
        # Check if already added
        cursor.execute("SELECT id FROM student_sports WHERE student_id = ? AND sport_id = ?", (user["user_id"], sport_id))
        if cursor.fetchone():
            raise HTTPException(status_code=400, detail="Sport is already added to your sports list")
            
        cursor.execute("""
            INSERT INTO student_sports (student_id, sport_id, skill_level, experience_years, training_goal, start_date)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user["user_id"], sport_id, req.skill_level, req.experience_years, req.training_goal, req.start_date))
        
        return {"message": "Sport successfully added to your profile", "sport_id": sport_id}

@router.delete("/student/{sport_id}")
def remove_student_sport(sport_id: int, user: dict = Depends(require_student)):
    with db_session() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM student_sports WHERE student_id = ? AND sport_id = ?", (user["user_id"], sport_id))
        return {"message": "Sport removed from profile"}
