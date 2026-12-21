class Temporary(Exception):
    def __init__(self, retry_after=0):
        self.retry_after = retry_after
