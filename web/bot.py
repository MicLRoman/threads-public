import time
import threading
from datetime import datetime
from web import db, scraper, generator, analyzer
from web.logger import get_logger

log = get_logger("bot")

class BotState:
    SLEEPING = "SLEEPING"
    RESEARCHING = "RESEARCHING"
    THINKING = "THINKING"
    READY = "READY"

class ThreadsBot:
    def __init__(self):
        self.state = BotState.SLEEPING
        self.status_message = "Zzz... waiting for morning or manual start."
        self.posts = []  # Holds the currently generated 5 posts
        self.metrics = {}  # live research/generation numbers for the UI
        self.last_error = None
        self._lock = threading.Lock()
        self._thread = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()

    def start_background(self):
        if self._thread is None or not self._thread.is_alive():
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def wake_up(self):
        """Force the bot out of sleep to start researching/generating."""
        with self._lock:
            if self.state == BotState.SLEEPING:
                self._wake_event.set()
            elif self.state == BotState.READY:
                # If we're ready, wake_up means 'generate new batch'
                self.posts = []
                self.state = BotState.SLEEPING
                self._wake_event.set()

    def apply_feedback(self, feedback_text: str):
        """User submitted feedback when bot is READY."""
        with self._lock:
            if self.state != BotState.READY:
                return False
            self.state = BotState.THINKING
            self.status_message = f"Applying feedback: '{feedback_text[:30]}...'"
        
        def _regen():
            try:
                # Save the feedback into DB (dummy post_id 0 to represent general feedback)
                db.save_feedback(post_id=0, sentiment="mixed", feedback_text=feedback_text)
                analyzer.learn_voice_from_feedback(limit=5)
                
                new_posts = generator.generate_daily_batch(n=5)
                with self._lock:
                    self.posts = new_posts
                    self.state = BotState.READY
                    self.status_message = "Done applying feedback. Ready for review."
            except Exception as e:
                with self._lock:
                    self.state = BotState.READY
                    self.last_error = str(e)
                    self.status_message = f"Failed to apply feedback: {e}"

        threading.Thread(target=_regen, daemon=True).start()
        return True

    def get_status(self):
        with self._lock:
            return {
                "state": self.state,
                "status_message": self.status_message,
                "posts": self.posts,
                "metrics": self.metrics,
                "last_error": self.last_error
            }

    def _set_state(self, state, msg):
        with self._lock:
            prev = self.state
            self.state = state
            self.status_message = msg
        if prev != state:
            log.info("state %s -> %s | %s", prev, state, msg)
        else:
            log.info("state %s | %s", state, msg)

    def _check_scheduled_posts(self):
        due = db.get_due_scheduled_posts()
        for p in due:
            # Simulate publishing
            db.update_my_post_stats(p["id"], posted=True, notes="Auto-published by bot.")
            print(f"[{datetime.utcnow().isoformat()}] Scheduled post #{p['id']} automatically published.")

    def _loop(self):
        while not self._stop_event.is_set():
            self._check_scheduled_posts()

            # 1. Sleep or wait for next action
            if self.state == BotState.SLEEPING:
                self._set_state(BotState.SLEEPING, "Sleeping... Click 'Wake Up Bot' to start the daily flow.")
            elif self.state == BotState.READY:
                # Keep current message but wait for trigger
                pass

            triggered = self._wake_event.wait(timeout=30)
            
            if self._stop_event.is_set():
                break
            
            if not triggered:
                continue # Just checked scheduled posts, loop again
                
            self._wake_event.clear()

            log.info("── research phase start ──")
            # 2. Research — pull the authenticated Threads feed via GraphQL
            self._set_state(BotState.RESEARCHING, "Pulling the Threads feed...")
            try:
                r = scraper.fetch_feed(save=True)
                fetched, saved = r.get("fetched", 0), r.get("saved", 0)
                self._set_state(BotState.RESEARCHING,
                                f"Feed: {fetched} posts pulled ({saved} new). Analyzing...")
                analyzed = analyzer.analyze_unanalyzed(limit=10)
                # publish live numbers for the UI
                rs = generator._research_stats()
                with self._lock:
                    self.metrics = {
                        "feed_fetched": fetched,
                        "feed_new": saved,
                        "analyzed": analyzed,
                        "viral_total": rs.get("feed_analyzed", 0),
                        "selling": rs.get("selling", 0),
                        "kb_insights": rs.get("kb_insights", 0),
                        "voice_rules": rs.get("voice_rules", 0),
                        "my_posts": rs.get("my_posts", 0),
                    }
                self._set_state(BotState.RESEARCHING,
                                f"Research done: {fetched} feed posts, {analyzed} analyzed.")
            except Exception as e:
                log.error("research error: %s", e)
                self.last_error = f"Research error: {e}"

            print("[bot] Starting thinking/generation phase", flush=True)
            # 3. Think / Generate
            self._set_state(BotState.THINKING, "Synthesizing insights and generating 5 posts...")
            try:
                new_posts = generator.generate_daily_batch(n=5)
                with self._lock:
                    self.posts = new_posts
            except Exception as e:
                print(f"[bot] Generation error: {e}", flush=True)
                self.last_error = f"Generation error: {e}"
                self._set_state(BotState.SLEEPING, f"Failed: {e}")
                continue

            # 4. Ready
            self._set_state(BotState.READY, "I've crafted 5 posts. Review them below.")

bot_instance = ThreadsBot()
