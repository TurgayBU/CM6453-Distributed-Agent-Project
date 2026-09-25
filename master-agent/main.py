"""
Master Agent - Main entry point
Responsible: ...
"""
import ollama

class MasterAgent:
    def __init__(self):
        self.agents = []
    
    def decompose_task(self, requirement: str):
        """Break down the requirement into subtasks"""
        # TODO: To be implemented in Sprint 1
        pass

if __name__ == "__main__":
    agent = MasterAgent()
    print("Master Agent started")
